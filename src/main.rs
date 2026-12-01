#![no_std]
#![no_main]
#![deny(
    clippy::mem_forget,
    reason = "mem::forget is generally not safe to do with esp_hal types, especially those \
    holding buffers for the duration of a data transfer."
)]

use core::cell::RefCell;

use embassy_executor::Spawner;
use embassy_net::{Runner, Stack, StackResources};
use embassy_sync::blocking_mutex::{Mutex, raw::CriticalSectionRawMutex};
use embassy_sync::signal::Signal;
use embassy_time::{Duration, Timer, with_timeout};
use esp_backtrace as _;
use esp_hal::{
    clock::CpuClock,
    gpio::{Level, Output, OutputConfig},
    psram::Psram,
    rng::Rng,
    timer::timg::TimerGroup,
};
use esp_radio::wifi::{
    AuthenticationMethodConfig, Config, ControllerConfig, Interface, WifiController,
    sta::StationConfig,
};
use log::{error, info, warn};
use magi::state::{Event, Machine};

extern crate alloc;

esp_bootloader_esp_idf::esp_app_desc!();

const SSID: &str = env!("WIFI_SSID");
const PASSWORD: &str = env!("WIFI_PASSWORD");

macro_rules! mk_static {
    ($t:ty,$val:expr) => {{
        static STATIC_CELL: static_cell::StaticCell<$t> = static_cell::StaticCell::new();
        #[deny(unused_attributes)]
        let x = STATIC_CELL.uninit().write($val);
        x
    }};
}

static MACHINE: Mutex<CriticalSectionRawMutex, RefCell<Machine>> =
    Mutex::new(RefCell::new(Machine::new()));
static LEDS_CHANGED: Signal<CriticalSectionRawMutex, ()> = Signal::new();

/// Feeds an event to the state machine and wakes the LED task.
fn send(e: Event) {
    MACHINE.lock(|m| m.borrow_mut().on(e));
    LEDS_CHANGED.signal(());
}

#[esp_rtos::main]
async fn main(spawner: Spawner) -> ! {
    esp_println::logger::init_logger_from_env();
    let p = esp_hal::init(esp_hal::Config::default().with_cpu_clock(CpuClock::max()));
    esp_alloc::heap_allocator!(#[esp_hal::ram(reclaimed)] size: 73744);
    let timg0 = TimerGroup::new(p.TIMG0);
    esp_rtos::start(timg0.timer0, p.FROM_CPU_INTR0);

    let psram = Psram::new(p.PSRAM, Default::default());
    info!("psram: {} KB", psram.raw_parts().1 / 1024);

    let out = |pin: esp_hal::gpio::AnyPin<'static>| Output::new(pin, Level::Low, OutputConfig::default());
    let leds = Leds {
        ready: out(p.GPIO13.into()),
        recording: out(p.GPIO12.into()),
        processing: out(p.GPIO15.into()),
        playing: out(p.GPIO14.into()),
        error: out(p.GPIO8.into()),
    };
    spawner.spawn(led_task(leds).unwrap());
    LEDS_CHANGED.signal(());

    let station = Config::Station(
        StationConfig::default()
            .with_ssid(SSID.try_into().unwrap())
            .with_authentication(AuthenticationMethodConfig::Wpa2Personal(
                PASSWORD.try_into().unwrap(),
            )),
    );
    let controller =
        WifiController::new(p.WIFI, ControllerConfig::default().with_initial_config(station))
            .unwrap();
    let rng = Rng::new();
    let seed = (rng.random() as u64) << 32 | rng.random() as u64;
    let (stack, runner) = embassy_net::new(
        Interface::station(),
        embassy_net::Config::dhcpv4(Default::default()),
        mk_static!(StackResources<3>, StackResources::<3>::new()),
        seed,
    );
    spawner.spawn(connection(controller).unwrap());
    spawner.spawn(net_task(runner).unwrap());
    spawner.spawn(link_task(stack).unwrap());

    loop {
        Timer::after_secs(3600).await;
    }
}

struct Leds {
    ready: Output<'static>,
    recording: Output<'static>,
    processing: Output<'static>,
    playing: Output<'static>,
    error: Output<'static>,
}

#[embassy_executor::task]
async fn led_task(mut leds: Leds) {
    loop {
        LEDS_CHANGED.wait().await;
        let l = MACHINE.lock(|m| m.borrow().leds());
        for (pin, on) in [
            (&mut leds.ready, l.ready),
            (&mut leds.recording, l.recording),
            (&mut leds.processing, l.processing),
            (&mut leds.playing, l.playing),
            (&mut leds.error, l.error),
        ] {
            pin.set_level(on.into());
        }
    }
}

#[embassy_executor::task]
async fn connection(mut controller: WifiController<'static>) {
    loop {
        match controller.connect_async().await {
            Ok(_) => {
                info!("wifi connected");
                let gone = controller.wait_for_disconnect_async().await;
                warn!("wifi disconnected: {gone:?}");
            }
            Err(e) => error!("wifi connect failed: {e:?}"),
        }
        send(Event::WifiDown);
        Timer::after_secs(5).await
    }
}

#[embassy_executor::task]
async fn net_task(mut runner: Runner<'static, Interface>) {
    runner.run().await
}

/// WifiUp once DHCP gives an address; again after every reconnect.
#[embassy_executor::task]
async fn link_task(stack: Stack<'static>) {
    loop {
        stack.wait_config_up().await;
        if let Some(c) = stack.config_v4() {
            info!("ip {}", c.address);
        }
        send(Event::WifiUp);
        // Poll: a dropped link may keep its DHCP config until the lease is re-tried.
        while stack.is_config_up() && stack.is_link_up() {
            let _ = with_timeout(Duration::from_secs(1), stack.wait_config_down()).await;
        }
    }
}
