#![no_std]
#![no_main]
#![deny(
    clippy::mem_forget,
    reason = "mem::forget is generally not safe to do with esp_hal types, especially those \
    holding buffers for the duration of a data transfer."
)]

use core::cell::RefCell;
use core::net::SocketAddrV4;

use embassy_executor::Spawner;
use embassy_net::{Runner, Stack, StackResources, tcp::TcpSocket};
use embassy_sync::blocking_mutex::{Mutex, raw::CriticalSectionRawMutex};
use embassy_sync::pipe::Pipe;
use embassy_sync::signal::Signal;
use embassy_time::{Duration, Instant, Timer, with_timeout};
use embedded_io_async::Write as _;
use esp_backtrace as _;
use esp_hal::{
    Blocking,
    clock::CpuClock,
    dma::{DmaRxStreamBuf, DmaTxStreamBuf},
    dma_rx_stream_buffer, dma_tx_stream_buffer,
    gpio::{Input, InputConfig, Level, Output, OutputConfig, Pull},
    i2s::master::{Channels, DataFormat, I2s, I2sRx, I2sTx, TdmConfig},
    psram::Psram,
    rng::Rng,
    time::Rate,
    timer::timg::TimerGroup,
};
use esp_radio::wifi::{
    AuthenticationMethodConfig, Config, ControllerConfig, Interface, WifiController,
    sta::StationConfig,
};
use log::{error, info, warn};
use odysseus::audio::{Carry, MAX_TURN_SAMPLES, RATE, mic_frames_to_pcm, pcm_to_stereo};
use odysseus::http::{HttpError, LAST_CHUNK, Response, chunk_header, request_head};
use odysseus::state::{Event, Machine, State};

extern crate alloc;

esp_bootloader_esp_idf::esp_app_desc!();

const SSID: &str = env!("WIFI_SSID");
const PASSWORD: &str = env!("WIFI_PASSWORD");
const SERVER: &str = env!("ODYSSEUS_SERVER"); // ip:port of the turn server

/// Mic PCM (s16le mono) from the mic task to the turn task, only while capturing. 1 s.
static MIC: Pipe<CriticalSectionRawMutex, 32_000> = Pipe::new();

/// Stereo bytes queued before the amp starts: 100 ms of jitter buffer.
const PREFILL: usize = RATE as usize / 10 * 4;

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

    // Mic: INMP441, 24-bit samples in 32-bit Philips slots, L/R tied low -> left slot.
    let mic = I2s::new(p.I2S0, p.DMA_CH0, i2s_config(DataFormat::Data32Channel32))
        .unwrap()
        .i2s_rx
        .with_bclk(p.GPIO11)
        .with_ws(p.GPIO10)
        .with_din(p.GPIO9)
        .build();
    let mic_buf = dma_rx_stream_buffer!(16 * 1024, 1024);

    // Amp: MAX98357A, 16-bit stereo; SD floating plays (L+R)/2.
    let amp = I2s::new(p.I2S1, p.DMA_CH1, i2s_config(DataFormat::Data16Channel16))
        .unwrap()
        .i2s_tx
        .with_bclk(p.GPIO18)
        .with_ws(p.GPIO17)
        .with_dout(p.GPIO16)
        .build();
    let button: &'static Input<'static> = mk_static!(
        Input<'static>,
        Input::new(p.GPIO0, InputConfig::default().with_pull(Pull::Up))
    );
    spawner.spawn(mic_task(mic, mic_buf, button).unwrap());
    let server: SocketAddrV4 = SERVER.parse().expect("ODYSSEUS_SERVER must be ip:port");
    spawner.spawn(
        turn_task(Turn {
            stack,
            server,
            button,
            amp: Some(amp),
            amp_buf: Some(dma_tx_stream_buffer!(16 * 1024, 2048)),
            rx: mk_static!([u8; 8192], [0; 8192]),
            tx: mk_static!([u8; 4096], [0; 4096]),
        })
        .unwrap(),
    );

    loop {
        Timer::after_secs(60).await;
        info!("psram: {} KB", psram.raw_parts().1 / 1024);
    }
}

fn i2s_config(format: DataFormat) -> TdmConfig {
    TdmConfig::new_tdm_philips()
        .with_sample_rate(Rate::from_hz(RATE))
        .with_data_format(format)
        .with_channels(Channels::STEREO)
}

/// Keeps the mic DMA drained. Its PCM goes into MIC only while the machine is Recording (the
/// Recording LED is lit) *and* BOOT is down, so no audio from after the release is queued. A DMA stream that
/// overflows stops for good (Wi-Fi start-up can hold the CPU longer than the buffer lasts), so a
/// stopped transfer is restarted.
#[embassy_executor::task]
async fn mic_task(
    mut rx: I2sRx<'static, Blocking>,
    mut buf: DmaRxStreamBuf,
    button: &'static Input<'static>,
) {
    let (mut frames, mut pcm) = ([0u8; 1024], [0u8; 256]);
    loop {
        let mut t = rx.read(buf).map_err(|e| e.0).unwrap();
        while !t.is_done() {
            // whole 8-byte L+R frames only, so samples stay aligned
            while t.available_bytes() >= 8 {
                let want = t.available_bytes().min(frames.len()) & !7;
                let got = t.pop(&mut frames[..want]);
                let n = mic_frames_to_pcm(&frames[..got], &mut pcm);
                if capturing(button) && MIC.try_write(&pcm[..n]).unwrap_or(0) < n {
                    warn!("mic: pipe full, dropped audio");
                }
            }
            Timer::after_millis(5).await;
        }
        warn!("mic: DMA overran, restarting");
        (rx, buf) = t.stop();
    }
}

fn capturing(button: &Input<'static>) -> bool {
    button.is_low() && MACHINE.lock(|m| m.borrow().capturing())
}

/// False once Wi-Fi dropped mid-turn: the turn must end now, whatever the link does next.
fn in_turn() -> bool {
    MACHINE.lock(|m| m.borrow().in_turn())
}

/// Writes all of `data`, giving up after 5 s (a stalled link must not hold the turn).
async fn put(sock: &mut TcpSocket<'_>, data: &[u8]) -> Result<(), TurnError> {
    match with_timeout(Duration::from_secs(5), sock.write_all(data)).await {
        Ok(r) => Ok(r?),
        Err(_) => Err(TurnError::Timeout),
    }
}

struct Turn {
    stack: Stack<'static>,
    server: SocketAddrV4,
    button: &'static Input<'static>,
    // Option: taken while a transfer owns them
    amp: Option<I2sTx<'static, Blocking>>,
    amp_buf: Option<DmaTxStreamBuf>,
    rx: &'static mut [u8; 8192],
    tx: &'static mut [u8; 4096],
}

#[derive(Debug)]
#[allow(dead_code)] // fields are read through Debug, in the log
enum TurnError {
    Connect,
    Net,
    /// Wi-Fi dropped mid-turn.
    Aborted,
    Timeout,
    Http(HttpError),
}

impl From<embassy_net::tcp::Error> for TurnError {
    fn from(_: embassy_net::tcp::Error) -> Self {
        TurnError::Net
    }
}

#[embassy_executor::task]
async fn turn_task(mut turn: Turn) {
    loop {
        wait_button(turn.button, true).await;
        if MACHINE.lock(|m| m.borrow().state) != State::Ready {
            wait_button(turn.button, false).await; // busy or offline: ignore the press
            continue;
        }
        send(Event::Pressed);
        let r = turn.run().await;
        match r {
            Ok(()) => send(Event::ReplyDone),
            Err(TurnError::Connect) => {
                warn!("turn: can't reach {SERVER}");
                send(Event::ConnectFailed)
            }
            Err(e) => {
                warn!("turn failed: {e:?}");
                send(Event::TurnFailed)
            }
        }
        wait_button(turn.button, false).await;
    }
}

/// Waits until BOOT has been held (`down`) or released for 20 ms.
async fn wait_button(b: &Input<'static>, down: bool) {
    let mut stable = 0;
    while stable < 4 {
        stable = if b.is_low() == down { stable + 1 } else { 0 };
        Timer::after_millis(5).await;
    }
}

impl Turn {
    async fn run(&mut self) -> Result<(), TurnError> {
        let mut sock = TcpSocket::new(self.stack, &mut self.rx[..], &mut self.tx[..]);
        sock.set_timeout(Some(Duration::from_secs(35))); // backstop; the read timeouts below are tighter
        MIC.clear();
        let ep = (*self.server.ip(), self.server.port());
        match with_timeout(Duration::from_secs(3), sock.connect(ep)).await {
            Ok(Ok(())) => {}
            _ => return Err(TurnError::Connect),
        }

        // Upload while the button is held, up to 30 s.
        let mut head = [0u8; 256];
        let n = request_head(SERVER, &mut head);
        put(&mut sock, &head[..n]).await?;
        let (mut pcm, mut samples, mut released) = ([0u8; 2048], 0u32, 0u32);
        loop {
            released = if self.button.is_high() { released + 1 } else { 0 };
            let end = if released >= 4 {
                Some(Event::Released)
            } else if samples >= MAX_TURN_SAMPLES {
                Some(Event::CapReached)
            } else {
                None
            };
            if !in_turn() {
                return Err(TurnError::Aborted);
            }
            // after the flag drops, take what is left in the pipe without waiting
            let n = match end {
                None => with_timeout(Duration::from_millis(5), MIC.read(&mut pcm)).await.unwrap_or(0),
                Some(_) => MIC.try_read(&mut pcm).unwrap_or(0),
            };
            if n > 0 {
                let mut ch = [0u8; 10];
                let h = chunk_header(n, &mut ch);
                put(&mut sock, &ch[..h]).await?;
                put(&mut sock, &pcm[..n]).await?;
                put(&mut sock, b"\r\n").await?;
                samples += n as u32 / 2;
            }
            if let (Some(e), 0) = (end, n) {
                put(&mut sock, LAST_CHUNK).await?;
                send(e);
                break;
            }
        }
        info!("turn: sent {} ms", samples * 1000 / RATE);

        // Reply: parse, convert to stereo, play.
        let mut resp = Response::new();
        let (mut net, mut body, mut joined, mut stereo) =
            ([0u8; 1024], [0u8; 1024], [0u8; 1025], [0u8; 2048]);
        let mut carry = Carry::default();
        let mut player = Player::new(self.amp.take().unwrap(), self.amp_buf.take().unwrap());
        // 30 s for the first audio byte, then 5 s per stall; read in 1 s slices to notice a Wi-Fi drop
        let mut deadline = Instant::now() + Duration::from_secs(30);
        let result = 'reply: loop {
            if resp.done() {
                break Ok(());
            }
            if !in_turn() {
                break Err(TurnError::Aborted);
            }
            let got = match with_timeout(Duration::from_secs(1), sock.read(&mut net)).await {
                Err(_) if Instant::now() >= deadline => break Err(TurnError::Timeout),
                Err(_) => continue,
                Ok(Err(e)) => break Err(e.into()),
                Ok(Ok(0)) => match resp.finish_eof() {
                    Ok(()) => break Ok(()),
                    Err(e) => break Err(TurnError::Http(e)),
                },
                Ok(Ok(n)) => n,
            };
            let mut input = &net[..got];
            while !input.is_empty() {
                let f = match resp.feed(input, &mut body) {
                    Ok(f) => f,
                    Err(e) => break 'reply Err(TurnError::Http(e)),
                };
                input = &input[f.consumed..];
                if f.produced > 0 {
                    deadline = Instant::now() + Duration::from_secs(5);
                }
                let whole = carry.push(&body[..f.produced], &mut joined);
                let n = pcm_to_stereo(whole, &mut stereo);
                player.play(&stereo[..n]).await;
                if f.consumed == 0 && f.produced == 0 {
                    break;
                }
            }
        };
        drop(sock); // frees the borrow of rx/tx (and aborts the connection)
        let r = self.finish(player, result).await;
        info!("turn: reply done ({r:?})");
        r
    }

    /// Plays out what is queued, stops the amp, and hands its parts back.
    async fn finish(&mut self, player: Player, r: Result<(), TurnError>) -> Result<(), TurnError> {
        let (amp, buf) = player.drain().await;
        self.amp = Some(amp);
        self.amp_buf = Some(buf);
        r
    }
}

/// Amp playback: queues PREFILL bytes before starting the DMA, restarts after an underrun.
struct Player {
    idle: Option<(I2sTx<'static, Blocking>, DmaTxStreamBuf)>,
    running: Option<esp_hal::i2s::master::I2sTxDmaTransfer<'static, Blocking, DmaTxStreamBuf>>,
    queued: usize,
}

impl Player {
    fn new(amp: I2sTx<'static, Blocking>, buf: DmaTxStreamBuf) -> Self {
        Player { idle: Some((amp, fresh(buf))), running: None, queued: 0 }
    }

    async fn play(&mut self, mut data: &[u8]) {
        if !data.is_empty() && self.running.is_none() && self.queued == 0 {
            send(Event::FirstReplyByte);
        }
        while !data.is_empty() {
            if let Some(t) = &mut self.running {
                if t.is_done() {
                    warn!("amp: underrun, rebuffering");
                    let (amp, buf) = self.running.take().unwrap().stop();
                    self.idle = Some((amp, fresh(buf)));
                    self.queued = 0;
                    continue;
                }
                let n = t.push(data);
                data = &data[n..];
                if n == 0 {
                    Timer::after_millis(2).await;
                }
            } else {
                let (_, buf) = self.idle.as_mut().unwrap();
                let n = buf.push(data);
                data = &data[n..];
                self.queued += n;
                if self.queued >= PREFILL || n == 0 {
                    self.start();
                }
            }
        }
    }

    fn start(&mut self) {
        let (amp, buf) = self.idle.take().unwrap();
        self.running = Some(amp.write(buf).map_err(|e| e.0).unwrap());
    }

    async fn drain(mut self) -> (I2sTx<'static, Blocking>, DmaTxStreamBuf) {
        if self.running.is_none() && self.queued > 0 {
            self.start(); // a reply shorter than the prefill
        }
        if let Some(mut t) = self.running.take() {
            // trailing silence so the last real samples reach the speaker, then wait for the end
            let silence = [0u8; 512];
            for _ in 0..16 {
                while t.push(&silence) == 0 && !t.is_done() {
                    Timer::after_millis(2).await;
                }
            }
            let _ = with_timeout(Duration::from_millis(500), async {
                while !t.is_done() {
                    Timer::after_millis(5).await;
                }
            })
            .await;
            let (amp, buf) = t.stop();
            return (amp, buf);
        }
        self.idle.take().unwrap()
    }
}

/// A stream buffer reset to empty (its descriptors may hold a stopped transfer's state).
fn fresh(buf: DmaTxStreamBuf) -> DmaTxStreamBuf {
    let (descriptors, buffer) = buf.split();
    DmaTxStreamBuf::new(descriptors, buffer).unwrap()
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
