#![no_std]
#![no_main]
#![deny(
    clippy::mem_forget,
    reason = "mem::forget is generally not safe to do with esp_hal types, especially those \
    holding buffers for the duration of a data transfer."
)]

use core::cell::RefCell;
use core::net::SocketAddrV4;
use core::sync::atomic::{AtomicBool, AtomicU32, Ordering};

use embassy_executor::Spawner;
use embassy_futures::join::join;
use embassy_net::{Runner, Stack, StackResources, tcp::TcpSocket};
use embassy_sync::blocking_mutex::{Mutex, raw::CriticalSectionRawMutex};
use embassy_sync::pipe::Pipe;
use embassy_sync::channel::Channel;
use embassy_sync::signal::Signal;
use embassy_time::{Duration, Instant, Ticker, Timer, with_timeout};
use embedded_io_async::Write as _;
use esp_backtrace as _;
use esp_bootloader_esp_idf::{
    ota::OtaImageState,
    ota_updater::OtaUpdater,
    partitions::{PARTITION_TABLE_MAX_LEN, PartitionType, read_partition_table},
};
use esp_hal::{
    Blocking,
    analog::adc::{Adc, AdcCalCurve, AdcConfig, Attenuation},
    clock::CpuClock,
    dma::{DmaRxStreamBuf, DmaTxStreamBuf},
    dma_rx_stream_buffer, dma_tx_stream_buffer,
    gpio::{Input, InputConfig, Level, Output, OutputConfig, Pull},
    i2s::master::{Channels, DataFormat, I2s, I2sRx, I2sTx, TdmConfig},
    peripherals::{ADC1, GPIO5},
    psram::Psram,
    rng::Rng,
    system::software_reset,
    time::Rate,
    timer::timg::TimerGroup,
};
use esp_storage::FlashStorage;
use esp_radio::wifi::{
    AuthenticationMethodConfig, Config, ControllerConfig, Interface, PowerSaveMode, WifiController,
    sta::StationConfig,
};
use log::{error, info, warn};
use nabu::audio::{CHIME_BYTES, Carry, FRAME, RATE, mic_frames_to_pcm, pcm_to_stereo};
use nabu::ota::{
    Manifest, encode_hex_32, get_request, parse_http_head, parse_manifest, validate_image_header,
};
use nabu::state::{Event, Machine, State};
use nabu::telemetry::{Window, parse_clock};
use nabu::wake::listen::Listener;
use nabu::wake::model::Interp;
use nabu::wake::word;
use nabu::ws::{Msg, Op, Parser, WsError, check_handshake, frame_header, handshake_request};
use static_cell::ConstStaticCell;

extern crate alloc;

esp_bootloader_esp_idf::esp_app_desc!();

const SSID: &str = env!("WIFI_SSID");
const PASSWORD: &str = env!("WIFI_PASSWORD");
const SERVER: &str = env!("NABU_SERVER"); // ip:port of the session server
/// ip:port of a QuestDB HTTP endpoint: debug telemetry (see telemetry.rs). Unset: none.
const TELEMETRY: Option<&str> = option_env!("NABU_TELEMETRY");
/// ip:port of a TCP listener that gets the exact s16le mono samples played (debug). Unset: none.
const TAP: Option<&str> = option_env!("NABU_TAP");

/// Mic PCM (s16le mono) from the mic task to the session task, only while capturing. 1 s.
static MIC: Pipe<CriticalSectionRawMutex, 32_000> = Pipe::new();

/// Stereo bytes queued before the amp starts: 200 ms of jitter buffer (replies arrive at real
/// time, so this is all the slack playback gets; the DMA buffer holds 256 ms).
const PREFILL: usize = RATE as usize / 5 * FRAME;
/// The amp's DMA stream buffer (`dma_tx_stream_buffer!` below).
const AMP_DMA: usize = 32 * 1024;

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
        mk_static!(StackResources<10>, StackResources::<10>::new()),
        seed,
    );
    spawner.spawn(connection(controller).unwrap());
    spawner.spawn(net_task(runner).unwrap());
    spawner.spawn(link_task(stack).unwrap());
    if let Some(addr) = TELEMETRY {
        let to: SocketAddrV4 = addr.parse().expect("NABU_TELEMETRY must be ip:port");
        spawner.spawn(vbus_task(p.ADC1, p.GPIO5).unwrap());
        spawner.spawn(window_task().unwrap());
        spawner.spawn(post_task(stack, to).unwrap());
        info!("telemetry to {addr}");
    }
    if let Some(addr) = TAP {
        let to: SocketAddrV4 = addr.parse().expect("NABU_TAP must be ip:port");
        spawner.spawn(tap_task(stack, to, &TAPPED, &TAP_UP).unwrap());
        // the mic while the amp plays, to the next port: what the speaker really sounded like
        let mic_to = SocketAddrV4::new(*to.ip(), to.port() + 1);
        spawner.spawn(tap_task(stack, mic_to, &MIC_TAPPED, &MIC_TAP_UP).unwrap());
    }

    // Mic: INMP441, 24-bit samples in 32-bit Philips slots, L/R tied low -> left slot.
    let mic = I2s::new(p.I2S0, p.DMA_CH0, i2s_config(DataFormat::Data32Channel32))
        .unwrap()
        .i2s_rx
        .with_bclk(p.GPIO11)
        .with_ws(p.GPIO10)
        .with_din(p.GPIO9)
        .build();
    let mic_buf = dma_rx_stream_buffer!(16 * 1024, 1024);

    // Amp: MAX98357A, 32-bit stereo slots (64x clock); SD floating plays (L+R)/2.
    let amp = I2s::new(p.I2S1, p.DMA_CH1, i2s_config(DataFormat::Data32Channel32))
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
    static WORD_ARENA: ConstStaticCell<[u8; word::ARENA]> = ConstStaticCell::new([0; word::ARENA]);
    let listener = Listener::new(Interp::new(&word::MODEL, WORD_ARENA.take()));
    info!("wake word: {}", word::WAKE_WORD);
    spawner.spawn(mic_task(mic, mic_buf, listener).unwrap());
    let server: SocketAddrV4 = SERVER.parse().expect("NABU_SERVER must be ip:port");
    let flash = FlashStorage::new(p.FLASH);
    spawner.spawn(ota_task(stack, server, flash).unwrap());
    spawner.spawn(device_task(stack, server).unwrap());
    spawner.spawn(
        session_task(Session {
            stack,
            server,
            button,
            amp: Some(amp),
            amp_buf: Some(dma_tx_stream_buffer!(AMP_DMA, 2048)),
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

/// Keeps the mic DMA drained and runs the wake-word listener on every sample. PCM goes into
/// MIC only while capturing (Listening: the Recording LED is lit and no reply is playing). A
/// DMA stream that overflows stops for good (Wi-Fi start-up can hold the CPU longer than the
/// buffer lasts), so a stopped transfer is restarted.
#[embassy_executor::task]
async fn mic_task(mut rx: I2sRx<'static, Blocking>, mut buf: DmaRxStreamBuf, mut listener: Listener) {
    let (mut frames, mut pcm) = ([0u8; 1024], [0u8; 256]);
    let (mut worst, mut busy, mut since) = (0u64, 0u64, Instant::now());
    loop {
        let mut t = rx.read(buf).map_err(|e| e.0).unwrap();
        while !t.is_done() {
            // whole 8-byte L+R frames only, so samples stay aligned
            while t.available_bytes() >= 8 {
                let want = t.available_bytes().min(frames.len()) & !7;
                let got = t.pop(&mut frames[..want]);
                let n = mic_frames_to_pcm(&frames[..got], &mut pcm);
                telem(|w| w.mic.feed(&pcm[..n]));
                if MIC_TAP_UP.load(Ordering::Relaxed) && AMP_ON.load(Ordering::Relaxed) {
                    let _ = to_pipe(&MIC_TAPPED, &pcm[..n]);
                }
                let start = Instant::now();
                let (mode, capture) = MACHINE.lock(|m| {
                    let m = m.borrow();
                    (m.mode(), m.capturing())
                });
                let heard = pcm[..n]
                    .chunks_exact(2)
                    .fold(false, |h, c| listener.push(mode, i16::from_le_bytes([c[0], c[1]])) | h);
                if heard {
                    info!("wake: heard {}", word::WAKE_WORD);
                    send(Event::Woke); // Opening: the session task picks it up from the machine
                }
                let us = start.elapsed().as_micros();
                (worst, busy) = (worst.max(us), busy + us);
                if capture && !to_pipe(&MIC, &pcm[..n]) {
                    warn!("mic: pipe full, dropped audio");
                }
            }
            let elapsed = since.elapsed().as_micros();
            if elapsed >= 10_000_000 {
                // timing gate: the listener must keep well inside real time
                info!("listen: worst {worst} us per <=8 ms chunk, {}% busy", busy * 100 / elapsed);
                (worst, busy, since) = (0, 0, Instant::now());
            }
            Timer::after_millis(5).await;
        }
        warn!("mic: DMA overran, restarting");
        (rx, buf) = t.stop();
    }
}

/// Queues all of `b` if it fits. A write stops at the pipe's wrap point, so it takes as many as
/// needed. False if bytes were dropped (the pipe really is full).
fn to_pipe<const N: usize>(pipe: &Pipe<CriticalSectionRawMutex, N>, mut b: &[u8]) -> bool {
    while !b.is_empty() {
        match pipe.try_write(b) {
            Ok(n @ 1..) => b = &b[n..],
            _ => return false,
        }
    }
    true
}

fn state() -> State {
    MACHINE.lock(|m| m.borrow().state)
}

/// Writes all of `data`, giving up after 5 s (a stalled link must not hold the session).
async fn put(sock: &mut TcpSocket<'_>, data: &[u8]) -> Result<(), SessionError> {
    match with_timeout(Duration::from_secs(5), sock.write_all(data)).await {
        Ok(r) => Ok(r?),
        Err(_) => Err(SessionError::Timeout),
    }
}

/// One WebSocket frame from the device (masked with a zero key: see ws.rs).
async fn put_frame(sock: &mut TcpSocket<'_>, op: Op, payload: &[u8]) -> Result<(), SessionError> {
    let mut h = [0u8; 14];
    let n = frame_header(op, payload.len(), &mut h);
    put(sock, &h[..n]).await?;
    put(sock, payload).await
}

struct Session {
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
enum SessionError {
    Connect,
    Net,
    /// Wi-Fi dropped.
    Aborted,
    /// Nothing from the server for 10 s, or a write stalled.
    Timeout,
    Ws(WsError),
}

impl From<embassy_net::tcp::Error> for SessionError {
    fn from(_: embassy_net::tcp::Error) -> Self {
        SessionError::Net
    }
}

impl From<WsError> for SessionError {
    fn from(e: WsError) -> Self {
        SessionError::Ws(e)
    }
}

/// Set by `device_task` when the server signals a pending alert on `/device`.
static ALERT_PENDING: AtomicBool = AtomicBool::new(false);

/// Atomically transitions Ready -> Alerting so a wake word, BOOT press, or OTA cannot collide.
fn try_begin_alert() -> bool {
    let started = MACHINE.lock(|m| {
        let mut m = m.borrow_mut();
        if m.state == State::Ready {
            m.on(Event::AlertStart);
            true
        } else {
            false
        }
    });
    if started {
        LEDS_CHANGED.signal(());
    }
    started
}

enum Trigger {
    Session,
    Alert,
}

#[embassy_executor::task]
async fn session_task(mut s: Session) {
    loop {
        #[cfg(feature = "selftest")]
        s.self_test().await;
        match wait_trigger(s.button).await {
            Trigger::Session => {
                match s.run().await {
                    Ok(()) => send(Event::Closed),
                    Err(e) => {
                        warn!("session failed: {e:?}");
                        send(Event::Failed)
                    }
                }
                info!("session over");
            }
            Trigger::Alert => {
                match s.run_alert().await {
                    Ok(dismissed) => {
                        if !dismissed {
                            send(Event::Closed);
                        }
                        info!("alert over (dismissed={dismissed})");
                    }
                    Err(e) => {
                        warn!("alert failed: {e:?}");
                        send(Event::Failed);
                    }
                }
            }
        }
        wait_button(s.button, false).await;
    }
}

/// Returns once a session or pending server alert is to start.
async fn wait_trigger(b: &Input<'static>) -> Trigger {
    let mut held = 0;
    loop {
        match state() {
            State::Opening => return Trigger::Session,
            State::Ready if held >= 4 => {
                send(Event::Pressed);
                return Trigger::Session;
            }
            State::Ready if ALERT_PENDING.swap(false, Ordering::AcqRel) => {
                if try_begin_alert() {
                    return Trigger::Alert;
                }
                ALERT_PENDING.store(true, Ordering::Release);
            }
            _ => {}
        }
        held = if b.is_low() { held + 1 } else { 0 };
        Timer::after_millis(5).await;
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

/// The wake chime. The machine is Opening, so the listener is off and nothing is captured.
async fn play_chime(amp: I2sTx<'static, Blocking>, buf: DmaTxStreamBuf) -> (I2sTx<'static, Blocking>, DmaTxStreamBuf) {
    let mut pcm = [0u8; CHIME_BYTES];
    let n = nabu::audio::chime(&mut pcm);
    let mut player = Player::new(amp, buf);
    player.play(&pcm[..n]).await;
    player.drain().await
}

/// Connects and upgrades `path`. Returns how many bytes after the handshake reply are already in
/// `buf` (the start of the server's first frames).
async fn open_ws(
    sock: &mut TcpSocket<'_>,
    server: SocketAddrV4,
    path: &str,
    buf: &mut [u8],
) -> Result<(usize, usize), SessionError> {
    let ep = (*server.ip(), server.port());
    match with_timeout(Duration::from_secs(3), sock.connect(ep)).await {
        Ok(Ok(())) => {}
        _ => return Err(SessionError::Connect),
    }
    let mut req = [0u8; 256];
    let n = handshake_request(SERVER, path, &mut req);
    put(sock, &req[..n]).await?;
    let mut have = 0;
    loop {
        let got = match with_timeout(Duration::from_secs(3), sock.read(&mut buf[have..])).await {
            Ok(Ok(0)) | Ok(Err(_)) | Err(_) => return Err(SessionError::Connect),
            Ok(Ok(n)) => n,
        };
        have += got;
        if let Some(head) = check_handshake(&buf[..have])? {
            return Ok((head, have));
        }
        if have == buf.len() {
            return Err(SessionError::Ws(WsError::Handshake));
        }
    }
}

impl Session {
    /// Debug (`--features selftest`, with telemetry): plays a reply clip from flash over and over,
    /// starting and stopping the amp exactly as a reply does, with gaps of 0.5 and 3 s in
    /// turn. Telemetry rows carry the round; the mic tells how loud each round really was.
    #[cfg(feature = "selftest")]
    async fn self_test(&mut self) {
        static CLIP: &[u8] = include_bytes!("../tap/clip.raw");
        const GAPS_MS: [u64; 2] = [500, 3000];
        const ROUNDS: u32 = 24;
        Timer::after_secs(20).await; // telemetry's clock and the taps first
        let mut player = Player::new(self.amp.take().unwrap(), self.amp_buf.take().unwrap());
        let mut stereo = [0u8; 512 * 4];
        for round in 1..=ROUNDS {
            let gap = GAPS_MS[(round as usize - 1) % GAPS_MS.len()];
            info!("selftest: round {round}/{ROUNDS}, then {gap} ms gap");
            ROUND.store(round, Ordering::Relaxed);
            for chunk in CLIP.chunks(512) {
                telem(|w| w.out.feed(chunk));
                let n = pcm_to_stereo(chunk, &mut stereo);
                player.play(&stereo[..n]).await;
            }
            player.finish().await;
            ROUND.store(0, Ordering::Relaxed);
            Timer::after_millis(gap).await;
        }
        info!("selftest: done");
        let (amp, buf) = player.drain().await;
        (self.amp, self.amp_buf) = (Some(amp), Some(buf));
    }

    /// One conversation: chime and connect together, then stream the mic while Listening and
    /// play what comes back, until the server closes, BOOT is pressed, or something fails.
    async fn run(&mut self) -> Result<(), SessionError> {
        let mut sock = TcpSocket::new(self.stack, &mut self.rx[..], &mut self.tx[..]);
        sock.set_timeout(Some(Duration::from_secs(15))); // backstop; the 10 s silence check is tighter
        let mut net = [0u8; 1024];
        let ((amp, amp_buf), opened) = join(
            play_chime(self.amp.take().unwrap(), self.amp_buf.take().unwrap()),
            open_ws(&mut sock, self.server, "/session", &mut net),
        )
        .await;
        let mut player = Player::new(amp, amp_buf);
        let result = match opened {
            Ok((head, have)) => {
                MIC.clear();
                send(Event::Opened);
                info!("session open");
                converse(&mut sock, &mut player, self.button, &mut net, head, have).await
            }
            Err(e) => Err(e),
        };
        if result.is_ok() {
            let _ = put_frame(&mut sock, Op::Close, &[]).await;
            let _ = with_timeout(Duration::from_millis(500), sock.flush()).await;
        }
        drop(sock); // frees the borrow of rx/tx (and aborts the connection if still open)
        let (amp, buf) = player.drain().await;
        (self.amp, self.amp_buf) = (Some(amp), Some(buf));
        result
    }

    /// Plays a proactive alert from `GET /alert` (timer ring / announcement). Returns `Ok(true)`
    /// when dismissed early by "Okay Nabu" or BOOT, `Ok(false)` when the server finished cleanly.
    async fn run_alert(&mut self) -> Result<bool, SessionError> {
        let mut sock = TcpSocket::new(self.stack, &mut self.rx[..], &mut self.tx[..]);
        sock.set_timeout(Some(Duration::from_secs(15)));
        let mut net = [0u8; 1024];
        let mut player = Player::new(self.amp.take().unwrap(), self.amp_buf.take().unwrap());
        let result = match open_ws(&mut sock, self.server, "/alert", &mut net).await {
            Ok((head, have)) => {
                info!("alert stream open");
                play_alert(&mut sock, &mut player, self.button, &mut net, head, have).await
            }
            Err(e) => Err(e),
        };
        let _ = put_frame(&mut sock, Op::Close, &[]).await;
        let _ = with_timeout(Duration::from_millis(300), sock.flush()).await;
        drop(sock);
        let (amp, buf) = match result {
            Ok(false) => player.drain().await,
            _ => player.stop_now(),
        };
        (self.amp, self.amp_buf) = (Some(amp), Some(buf));
        result
    }
}

/// Streams alert PCM from `/alert` until the server closes or the user stops it with
/// "Okay Nabu" (which transitions Alerting -> Ready) or BOOT.
async fn play_alert(
    sock: &mut TcpSocket<'_>,
    player: &mut Player,
    button: &Input<'static>,
    net: &mut [u8; 1024],
    head: usize,
    have: usize,
) -> Result<bool, SessionError> {
    let mut parser = Parser::new();
    let mut carry = Carry::default();
    let (mut joined, mut stereo) = ([0u8; 1025], [0u8; 1024 * 4]);
    let (mut pending_pause, mut closed, mut pong) = (false, false, None::<([u8; 125], usize)>);
    let (mut last_rx, mut last_ping) = (Instant::now(), Instant::now());
    let (mut armed, mut held) = (button.is_high(), 0);
    let mut first = Some((head, have));
    loop {
        if state() != State::Alerting {
            info!("alert: dismissed");
            return Ok(true);
        }
        armed |= button.is_high();
        held = if armed && button.is_low() { held + 1 } else { 0 };
        if held >= 2 {
            info!("alert: dismissed by BOOT");
            send(Event::Pressed);
            return Ok(true);
        }
        if last_ping.elapsed() >= Duration::from_secs(5) {
            put_frame(sock, Op::Ping, &[]).await?;
            last_ping = Instant::now();
        }
        if last_rx.elapsed() >= Duration::from_secs(15) {
            return Err(SessionError::Timeout);
        }
        let (start, got) = match first.take() {
            Some(f) => f,
            None => match with_timeout(Duration::from_millis(10), sock.read(&mut net[..])).await {
                Err(_) => continue,
                Ok(Err(e)) => return Err(e.into()),
                Ok(Ok(0)) => return Ok(false),
                Ok(Ok(n)) => (0, n),
            },
        };
        last_rx = Instant::now();
        let mut audio = [0u8; 1024];
        let mut audio_len = 0;
        parser.feed(&net[start..got], |m| match m {
            Msg::Binary(d) => {
                audio[audio_len..audio_len + d.len()].copy_from_slice(d);
                audio_len += d.len();
            }
            Msg::Text(t) => match event_type(t) {
                Some(b"pause") => pending_pause = true,
                _ => {}
            },
            Msg::Ping(d) => {
                let mut p = [0u8; 125];
                p[..d.len()].copy_from_slice(d);
                pong = Some((p, d.len()));
            }
            Msg::Close => closed = true,
        })?;
        if audio_len > 0 {
            let whole = carry.push(&audio[..audio_len], &mut joined);
            let n = pcm_to_stereo(whole, &mut stereo);
            player.play(&stereo[..n]).await;
        }
        if let Some((p, n)) = pong.take() {
            put_frame(sock, Op::Pong, &p[..n]).await?;
        }
        if pending_pause {
            pending_pause = false;
            player.finish().await;
        }
        if closed {
            return Ok(false);
        }
    }
}

/// Persistent lightweight control WebSocket (`GET /device`): receives `{"type":"alert"}` nudges
/// from the server whenever a timer expires or an announcement is queued.
#[embassy_executor::task]
async fn device_task(stack: Stack<'static>, server: SocketAddrV4) {
    static RX: ConstStaticCell<[u8; 1024]> = ConstStaticCell::new([0; 1024]);
    static TX: ConstStaticCell<[u8; 256]> = ConstStaticCell::new([0; 256]);
    let rx = RX.take();
    let tx = TX.take();
    let mut net = [0u8; 512];

    loop {
        stack.wait_config_up().await;
        let mut sock = TcpSocket::new(stack, &mut rx[..], &mut tx[..]);
        sock.set_timeout(Some(Duration::from_secs(45)));
        if let Ok((head, have)) = open_ws(&mut sock, server, "/device", &mut net).await {
            info!("device: control channel connected");
            let mut parser = Parser::new();
            let (mut last_rx, mut last_ping) = (Instant::now(), Instant::now());
            let mut first = Some((head, have));
            loop {
                if !stack.is_config_up() {
                    break;
                }
                if last_ping.elapsed() >= Duration::from_secs(20) {
                    if put_frame(&mut sock, Op::Ping, &[]).await.is_err() {
                        break;
                    }
                    last_ping = Instant::now();
                }
                if last_rx.elapsed() >= Duration::from_secs(45) {
                    warn!("device: control channel timed out");
                    break;
                }
                let (start, got) = match first.take() {
                    Some(f) => f,
                    None => match with_timeout(Duration::from_millis(100), sock.read(&mut net[..])).await {
                        Err(_) => continue,
                        Ok(Ok(n @ 1..)) => (0, n),
                        Ok(_) => break,
                    },
                };
                last_rx = Instant::now();
                let mut closed = false;
                let mut pong = None::<([u8; 125], usize)>;
                if parser
                    .feed(&net[start..got], |m| match m {
                        Msg::Text(t) => {
                            if event_type(t) == Some(b"alert") {
                                info!("device: alert queued");
                                ALERT_PENDING.store(true, Ordering::Release);
                            }
                        }
                        Msg::Ping(d) => {
                            let mut p = [0u8; 125];
                            p[..d.len()].copy_from_slice(d);
                            pong = Some((p, d.len()));
                        }
                        Msg::Close => closed = true,
                        Msg::Binary(_) => {}
                    })
                    .is_err()
                {
                    break;
                }
                if let Some((p, n)) = pong.take() {
                    if put_frame(&mut sock, Op::Pong, &p[..n]).await.is_err() {
                        break;
                    }
                }
                if closed {
                    break;
                }
            }
            warn!("device: control channel disconnected");
        }
        sock.abort();
        drop(sock);
        Timer::after_secs(5).await;
    }
}

/// The open session. `net[head..have]` holds bytes read after the handshake.
async fn converse(
    sock: &mut TcpSocket<'_>,
    player: &mut Player,
    button: &Input<'static>,
    net: &mut [u8; 1024],
    head: usize,
    have: usize,
) -> Result<(), SessionError> {
    let mut parser = Parser::new();
    let mut carry = Carry::default();
    let (mut pcm, mut joined, mut stereo) = ([0u8; 2048], [0u8; 1025], [0u8; 1024 * 4]);
    // what the parser saw, acted on after each feed (it borrows the bytes it hands over)
    let (mut pending_listen, mut closed, mut pong) = (false, false, None::<([u8; 125], usize)>);
    let (mut last_rx, mut last_ping) = (Instant::now(), Instant::now());
    // the press that opened the session must be released before BOOT can close it
    let (mut armed, mut held) = (button.is_high(), 0);
    let mut first = Some((head, have));
    loop {
        if !MACHINE.lock(|m| m.borrow().in_session()) {
            return Err(SessionError::Aborted);
        }
        armed |= button.is_high();
        held = if armed && button.is_low() { held + 1 } else { 0 };
        if held >= 2 {
            info!("session: closed by BOOT");
            return Ok(());
        }
        if state() == State::Listening {
            if let Ok(n @ 1..) = MIC.try_read(&mut pcm) {
                put_frame(sock, Op::Binary, &pcm[..n]).await?;
            }
        }
        if last_ping.elapsed() >= Duration::from_secs(5) {
            put_frame(sock, Op::Ping, &[]).await?;
            last_ping = Instant::now();
        }
        if last_rx.elapsed() >= Duration::from_secs(10) {
            return Err(SessionError::Timeout);
        }
        let (start, got) = match first.take() {
            Some(f) => f,
            None => match with_timeout(Duration::from_millis(10), sock.read(&mut net[..])).await {
                Err(_) => continue,
                Ok(Err(e)) => return Err(e.into()),
                Ok(Ok(0)) => return Ok(()), // server hung up without a close frame
                Ok(Ok(n)) => (0, n),
            },
        };
        last_rx = Instant::now();
        let mut audio = [0u8; 1024];
        let mut audio_len = 0;
        parser.feed(&net[start..got], |m| match m {
            Msg::Binary(d) => {
                audio[audio_len..audio_len + d.len()].copy_from_slice(d);
                audio_len += d.len();
            }
            Msg::Text(t) => match event_type(t) {
                Some(b"listening") => pending_listen = true,
                Some(b"thinking") => send(Event::ServerThinking),
                Some(b"speaking") => send(Event::ServerSpeaking),
                _ => warn!("session: unknown event"),
            },
            Msg::Ping(d) => {
                let mut p = [0u8; 125];
                p[..d.len()].copy_from_slice(d);
                pong = Some((p, d.len()));
            }
            Msg::Close => closed = true,
        })?;
        if audio_len > 0 {
            let whole = carry.push(&audio[..audio_len], &mut joined);
            telem(|w| {
                w.rx += audio_len as u32;
                w.out.feed(whole);
            });
            if TAP_UP.load(Ordering::Relaxed) && !to_pipe(&TAPPED, whole) {
                warn!("tap: pipe full, dropped audio");
            }
            let n = pcm_to_stereo(whole, &mut stereo);
            player.play(&stereo[..n]).await;
        }
        if let Some((p, n)) = pong.take() {
            put_frame(sock, Op::Pong, &p[..n]).await?;
        }
        if pending_listen {
            // the user's turn starts once the reply has finished playing
            pending_listen = false;
            player.finish().await;
            MIC.clear();
            send(Event::ServerListening);
        }
        if closed {
            return Ok(());
        }
    }
}

/// The `type` of a server event: `{"type":"listening"}` → `listening`.
fn event_type(t: &[u8]) -> Option<&[u8]> {
    let key = b"\"type\":\"";
    let at = t.windows(key.len()).position(|w| w == key)? + key.len();
    let len = t[at..].iter().position(|&b| b == b'"')?;
    Some(&t[at..at + len])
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
            send(Event::ServerSpeaking); // reply audio can beat the "speaking" event
        }
        while !data.is_empty() {
            if let Some(t) = &mut self.running {
                if t.is_done() {
                    warn!("amp: underrun, rebuffering");
                    telem(|w| w.underruns += 1);
                    AMP_ON.store(false, Ordering::Relaxed);
                    let (amp, buf) = self.running.take().unwrap().stop();
                    self.idle = Some((amp, fresh(buf)));
                    self.queued = 0;
                    continue;
                }
                let n = t.push(data);
                data = &data[n..];
                let queued = (AMP_DMA - t.available_bytes()) as u32;
                telem(|w| w.dma(queued));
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

    /// Plays out what is queued and goes idle, keeping the amp for the next reply.
    async fn finish(&mut self) {
        let done = core::mem::replace(self, Player { idle: None, running: None, queued: 0 });
        let (amp, buf) = done.drain().await;
        *self = Player::new(amp, buf);
    }

    fn start(&mut self) {
        let (amp, buf) = self.idle.take().unwrap();
        self.running = Some(amp.write(buf).map_err(|e| e.0).unwrap());
        AMP_ON.store(true, Ordering::Relaxed);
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
            AMP_ON.store(false, Ordering::Relaxed);
            let (amp, buf) = t.stop();
            return (amp, buf);
        }
        self.idle.take().unwrap()
    }

    /// Stops playback immediately without draining trailing silence (for instant alert dismissal).
    fn stop_now(mut self) -> (I2sTx<'static, Blocking>, DmaTxStreamBuf) {
        if let Some(t) = self.running.take() {
            AMP_ON.store(false, Ordering::Relaxed);
            return t.stop();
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
                // modem sleep delays incoming packets by up to a beacon interval: replies stutter
                if let Err(e) = controller.set_power_saving(PowerSaveMode::None) {
                    warn!("wifi: can't turn power saving off: {e:?}");
                }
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

static TELEM: Mutex<CriticalSectionRawMutex, RefCell<Window>> = Mutex::new(RefCell::new(Window::new()));
/// Closed windows: (board µs, state, stats), waiting to be posted. Full: rows are dropped.
static ROWS: Channel<CriticalSectionRawMutex, (u64, State, Window), 128> = Channel::new();

/// Adds to the current telemetry window; nothing when telemetry is off.
fn telem(f: impl FnOnce(&mut Window)) {
    if TELEMETRY.is_some() {
        TELEM.lock(|w| f(&mut w.borrow_mut()));
    }
}

/// USB 5 V through a 10k/10k divider into GPIO5 (ADC1). Bursts of 4 reads every ms (~3 kHz):
/// catches sag over a millisecond or more, not single switching spikes.
#[embassy_executor::task]
async fn vbus_task(adc: ADC1<'static>, pin: GPIO5<'static>) {
    let mut cfg = AdcConfig::new();
    let mut pin = cfg.enable_pin_with_cal::<_, AdcCalCurve<ADC1<'static>>>(pin, Attenuation::_11dB);
    let mut adc = Adc::new(adc, cfg);
    loop {
        for _ in 0..4 {
            let mv = adc.read_blocking(&mut pin) * 2;
            telem(|w| w.vbus(mv));
        }
        Timer::after_millis(1).await;
    }
}

/// Closes a telemetry window every 20 ms.
#[embassy_executor::task]
async fn window_task() {
    let mut tick = Ticker::every(Duration::from_millis(20));
    loop {
        tick.next().await;
        let mut w = TELEM.lock(|w| w.borrow_mut().take());
        w.round = ROUND.load(Ordering::Relaxed);
        let _ = ROWS.try_send((Instant::now().as_micros(), state(), w));
    }
}

/// Once a second, posts the closed windows to QuestDB as line protocol, stamped with QuestDB's
/// own clock (read once at start).
#[embassy_executor::task]
async fn post_task(stack: Stack<'static>, to: SocketAddrV4) {
    let body = mk_static!([u8; 16384], [0; 16384]);
    let mut reply = [0u8; 512];
    let mut clock = None; // (QuestDB µs, board µs) at the same moment
    loop {
        Timer::after_secs(1).await;
        stack.wait_config_up().await;
        let Some((q, b)) = clock else {
            let at = Instant::now().as_micros();
            match http(stack, to, "GET /exec?query=select%20systimestamp()%3A%3Along", &[], &mut reply).await {
                Ok(n) => clock = parse_clock(&reply[..n]).map(|q| (q, at)),
                Err(()) => warn!("telemetry: no clock from {to}"),
            }
            continue;
        };
        let mut n = 0;
        while let Ok((t, st, w)) = ROWS.try_receive() {
            let ns = (q as i64 + t as i64 - b as i64) as u64 * 1000;
            n += w.line(st, ns, &mut body[n..]); // 0 when full: that row is dropped
        }
        if n > 0 && !matches!(http(stack, to, "POST /write", &body[..n], &mut reply).await, Ok(r) if reply[..r].starts_with(b"HTTP/1.1 2")) {
            warn!("telemetry: post failed");
        }
    }
}

/// One request on a fresh connection; the reply (its first bytes) goes into `reply`.
async fn http(stack: Stack<'static>, to: SocketAddrV4, line: &str, body: &[u8], reply: &mut [u8]) -> Result<usize, ()> {
    let (mut rx, mut tx) = ([0u8; 1024], [0u8; 2048]);
    let mut sock = TcpSocket::new(stack, &mut rx, &mut tx);
    let head = alloc::format!("{line} HTTP/1.1\r\nHost: {to}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", body.len());
    let r = with_timeout(Duration::from_secs(3), async {
        sock.connect((*to.ip(), to.port())).await.map_err(|_| ())?;
        sock.write_all(head.as_bytes()).await.map_err(|_| ())?;
        sock.write_all(body).await.map_err(|_| ())?;
        let mut n = 0;
        while n < reply.len() {
            match sock.read(&mut reply[n..]).await {
                Ok(0) | Err(_) => break,
                Ok(m) => n += m,
            }
            // QuestDB keeps the connection open: stop at the end of a 204 or a chunked body
            let r = &reply[..n];
            if r.ends_with(b"\r\n\r\n") && (r.starts_with(b"HTTP/1.1 204") || r.ends_with(b"0\r\n\r\n")) {
                break;
            }
        }
        Ok(n)
    })
    .await;
    sock.abort();
    r.unwrap_or(Err(()))
}

type TapPipe = Pipe<CriticalSectionRawMutex, 32_000>;
/// Played samples on their way to the tap listener: 1 s. Written only while it is connected.
static TAPPED: TapPipe = Pipe::new();
static TAP_UP: AtomicBool = AtomicBool::new(false);
/// Mic samples while the amp plays, for the mic tap listener.
static MIC_TAPPED: TapPipe = Pipe::new();
static MIC_TAP_UP: AtomicBool = AtomicBool::new(false);
/// The amp's DMA transfer is running.
static AMP_ON: AtomicBool = AtomicBool::new(false);

/// Streams `pipe` to the listener at `to` (`up` while connected), reconnecting every 5 s while
/// it isn't there.
#[embassy_executor::task(pool_size = 2)]
async fn tap_task(stack: Stack<'static>, to: SocketAddrV4, pipe: &'static TapPipe, up: &'static AtomicBool) {
    let (mut rx, mut tx) = ([0u8; 256], [0u8; 8192]);
    let mut buf = [0u8; 2048];
    loop {
        stack.wait_config_up().await;
        let mut sock = TcpSocket::new(stack, &mut rx[..], &mut tx[..]);
        sock.set_keep_alive(Some(Duration::from_secs(10))); // idle between replies is fine
        if sock.connect((*to.ip(), to.port())).await.is_ok() {
            info!("tap: connected to {to}");
            pipe.clear();
            up.store(true, Ordering::Relaxed);
            loop {
                let n = pipe.read(&mut buf).await;
                if sock.write_all(&buf[..n]).await.is_err() {
                    break;
                }
            }
            up.store(false, Ordering::Relaxed);
            warn!("tap: connection lost");
        }
        sock.abort();
        drop(sock);
        Timer::after_secs(5).await;
    }
}

/// The self-test round now playing (0: none), for telemetry rows.
static ROUND: AtomicU32 = AtomicU32::new(0);

/// Atomically transitions Ready -> Updating so a wake word or BOOT press cannot collide with OTA.
fn try_begin_ota() -> bool {
    let started = MACHINE.lock(|m| {
        let mut m = m.borrow_mut();
        if m.state == State::Ready {
            m.on(Event::OtaStart);
            true
        } else {
            false
        }
    });
    if started {
        LEDS_CHANGED.signal(());
    }
    started
}

#[derive(Debug)]
#[allow(dead_code)] // fields are read through Debug, in the log
enum OtaError {
    Net,
    Http(u16),
    BadImage,
    Flash,
    Aborted,
}

impl OtaError {
    fn permanent(&self) -> bool {
        matches!(self, OtaError::BadImage)
    }
}

/// Checks `GET /ota/manifest` on the nabu server right after Wi-Fi comes up and every 30 s while
/// `Ready`. If a different valid image is staged, streams it into the inactive OTA slot, verifies
/// its SHA-256 directly from flash, activates the slot, and reboots.
#[embassy_executor::task]
async fn ota_task(stack: Stack<'static>, server: SocketAddrV4, mut flash: FlashStorage<'static>) {
    static PT_BUF: ConstStaticCell<[u8; PARTITION_TABLE_MAX_LEN]> =
        ConstStaticCell::new([0; PARTITION_TABLE_MAX_LEN]);
    static SECTOR: ConstStaticCell<[u8; 4096]> = ConstStaticCell::new([0; 4096]);
    static RX: ConstStaticCell<[u8; 4096]> = ConstStaticCell::new([0; 4096]);
    static TX: ConstStaticCell<[u8; 512]> = ConstStaticCell::new([0; 512]);

    let pt_buf = PT_BUF.take();
    let sector = SECTOR.take();
    let rx = RX.take();
    let tx = TX.take();

    stack.wait_config_up().await;

    // Confirm we booted from a valid dual-OTA partition table and mark the image valid if needed.
    let running_sha = match ota_boot_check(&mut flash, pt_buf) {
        Ok(sha) => sha,
        Err(()) => {
            warn!("ota: disabled (no dual-OTA partition table; flash once over USB with partitions.csv)");
            return;
        }
    };

    let mut hex = [0u8; 64];
    encode_hex_32(&running_sha, &mut hex);
    if let Ok(s) = core::str::from_utf8(&hex[..12]) {
        info!("ota: ready, running sha {s}...");
    }

    let mut failed_sha: Option<[u8; 32]> = None;
    loop {
        if state() == State::Ready && stack.is_config_up() {
            if let Some(manifest) = fetch_manifest(stack, server, rx, tx).await {
                if manifest.sha256 != running_sha
                    && failed_sha != Some(manifest.sha256)
                    && try_begin_ota()
                {
                    let mut mhex = [0u8; 64];
                    encode_hex_32(&manifest.sha256, &mut mhex);
                    let short = core::str::from_utf8(&mhex[..12]).unwrap_or("?");
                    info!("ota: downloading {} bytes (sha {short}...)", manifest.size);
                    match apply_ota(stack, server, &mut flash, pt_buf, sector, rx, tx, manifest).await {
                        Ok(()) => {
                            info!("ota: verified, rebooting");
                            Timer::after_millis(200).await;
                            software_reset();
                        }
                        Err(e) => {
                            error!("ota: failed ({e:?})");
                            if e.permanent() {
                                failed_sha = Some(manifest.sha256);
                            }
                            send(Event::OtaFailed);
                        }
                    }
                }
            }
        }
        Timer::after_secs(30).await;
    }
}

/// Validates the dual-OTA partition table, confirms the booted slot if pending verify, and
/// returns the booted app image's ESP-IDF SHA-256 validation digest.
fn ota_boot_check(
    flash: &mut FlashStorage<'_>,
    pt_buf: &mut [u8; PARTITION_TABLE_MAX_LEN],
) -> Result<[u8; 32], ()> {
    {
        let mut updater = OtaUpdater::new(flash, pt_buf).map_err(|_| ())?;
        match updater.current_ota_state() {
            Ok(OtaImageState::PendingVerify) | Ok(OtaImageState::New) => {
                if let Err(e) = updater.set_current_ota_state(OtaImageState::Valid) {
                    warn!("ota: could not mark image valid: {e:?}");
                } else {
                    info!("ota: confirmed running image valid");
                }
            }
            _ => {}
        }
    }
    let pt = read_partition_table(flash, pt_buf).map_err(|_| ())?;
    let booted = pt.booted_partition().map_err(|_| ())?.ok_or(())?;
    info!("ota: booted partition {}", booted.label_as_str());
    booted.sha256(flash).map_err(|_| ())
}

async fn fetch_manifest(
    stack: Stack<'static>,
    server: SocketAddrV4,
    rx: &mut [u8],
    tx: &mut [u8],
) -> Option<Manifest> {
    let mut sock = TcpSocket::new(stack, rx, tx);
    sock.set_timeout(Some(Duration::from_secs(5)));
    let mut req = [0u8; 160];
    let req_len = get_request(SERVER, "/ota/manifest", &mut req)?;
    let mut buf = [0u8; 512];
    let res = with_timeout(Duration::from_secs(5), async {
        sock.connect((*server.ip(), server.port())).await.ok()?;
        sock.write_all(&req[..req_len]).await.ok()?;
        let mut have = 0;
        let head = loop {
            if have == buf.len() {
                return None;
            }
            let n = sock.read(&mut buf[have..]).await.ok()?;
            if n == 0 {
                return None;
            }
            have += n;
            if let Some(h) = parse_http_head(&buf[..have]) {
                break h;
            }
        };
        if head.status != 200 {
            return None;
        }
        let target = head.content_length.map(|cl| head.body_offset.saturating_add(cl));
        while have < buf.len() {
            if let Some(t) = target {
                if have >= t {
                    break;
                }
            }
            match sock.read(&mut buf[have..]).await {
                Ok(0) | Err(_) => break,
                Ok(n) => have += n,
            }
        }
        let body_end = target.map(|t| t.min(have)).unwrap_or(have);
        parse_manifest(&buf[head.body_offset..body_end])
    })
    .await;
    sock.abort();
    res.ok().flatten()
}

#[allow(clippy::too_many_arguments)]
async fn apply_ota(
    stack: Stack<'static>,
    server: SocketAddrV4,
    flash: &mut FlashStorage<'_>,
    pt_buf: &mut [u8; PARTITION_TABLE_MAX_LEN],
    sector: &mut [u8; 4096],
    rx: &mut [u8],
    tx: &mut [u8],
    manifest: Manifest,
) -> Result<(), OtaError> {
    let total = manifest.size as usize;
    if total < 64 {
        return Err(OtaError::BadImage);
    }

    // Stream firmware into the inactive OTA partition.
    let next_slot = {
        let mut updater = OtaUpdater::new(flash, pt_buf).map_err(|_| OtaError::Flash)?;
        let (mut region, next_slot) = updater.next_partition().map_err(|_| OtaError::Flash)?;
        if total > region.partition_size() {
            return Err(OtaError::BadImage);
        }

        let mut sock = TcpSocket::new(stack, rx, tx);
        sock.set_timeout(Some(Duration::from_secs(10)));
        let mut req = [0u8; 160];
        let req_len = get_request(SERVER, "/ota/firmware.bin", &mut req).ok_or(OtaError::Net)?;

        let mut net = [0u8; 1024];
        let download_res: Result<(), OtaError> = async {
            with_timeout(Duration::from_secs(5), sock.connect((*server.ip(), server.port())))
                .await
                .map_err(|_| OtaError::Net)?
                .map_err(|_| OtaError::Net)?;
            with_timeout(Duration::from_secs(5), sock.write_all(&req[..req_len]))
                .await
                .map_err(|_| OtaError::Net)?
                .map_err(|_| OtaError::Net)?;

            // Read HTTP headers
            let mut have = 0;
            let head = loop {
                if have == net.len() {
                    return Err(OtaError::Net);
                }
                let n = with_timeout(Duration::from_secs(5), sock.read(&mut net[have..]))
                    .await
                    .map_err(|_| OtaError::Net)?
                    .map_err(|_| OtaError::Net)?;
                if n == 0 {
                    return Err(OtaError::Net);
                }
                have += n;
                if let Some(h) = parse_http_head(&net[..have]) {
                    break h;
                }
            };
            if head.status != 200 {
                return Err(OtaError::Http(head.status));
            }
            if head.content_length != Some(total) {
                return Err(OtaError::BadImage);
            }

            let mut written = 0usize;
            let mut filled = (have - head.body_offset).min(total);
            if filled > 0 {
                sector[..filled]
                    .copy_from_slice(&net[head.body_offset..head.body_offset + filled]);
            }
            let mut checked_hdr = false;
            if filled >= 24 {
                if !validate_image_header(&sector[..filled]) {
                    return Err(OtaError::BadImage);
                }
                checked_hdr = true;
            }
            if filled > 0 && (filled == sector.len() || written + filled == total) {
                region.write(written as u32, &sector[..filled]).map_err(|_| OtaError::Flash)?;
                written += filled;
                filled = 0;
            }

            while written + filled < total {
                if state() != State::Updating {
                    return Err(OtaError::Aborted);
                }
                let n = with_timeout(Duration::from_secs(10), sock.read(&mut net[..]))
                    .await
                    .map_err(|_| OtaError::Net)?
                    .map_err(|_| OtaError::Net)?;
                if n == 0 {
                    return Err(OtaError::Net);
                }

                let mut off = 0;
                while off < n && written + filled < total {
                    let remaining_total = total - (written + filled);
                    let take = (sector.len() - filled).min(n - off).min(remaining_total);
                    sector[filled..filled + take].copy_from_slice(&net[off..off + take]);
                    filled += take;
                    off += take;

                    if !checked_hdr && filled >= 24 {
                        if !validate_image_header(&sector[..filled]) {
                            return Err(OtaError::BadImage);
                        }
                        checked_hdr = true;
                    }

                    if filled == sector.len() || written + filled == total {
                        region.write(written as u32, &sector[..filled]).map_err(|_| OtaError::Flash)?;
                        written += filled;
                        filled = 0;
                        // Yield between 4 KB flash writes so Wi-Fi/TCP stay responsive.
                        Timer::after_millis(1).await;
                    }
                }
            }
            if written != total || !checked_hdr {
                return Err(OtaError::BadImage);
            }
            Ok(())
        }
        .await;
        sock.abort();
        download_res?;
        next_slot
    };

    // Verify the written image directly from flash before touching otadata.
    let verified = {
        let pt = read_partition_table(flash, pt_buf).map_err(|_| OtaError::Flash)?;
        let part = pt
            .find_partition(PartitionType::App(next_slot))
            .map_err(|_| OtaError::Flash)?
            .ok_or(OtaError::Flash)?;
        part.sha256(flash).map_err(|_| OtaError::BadImage)?
    };
    if verified != manifest.sha256 {
        return Err(OtaError::BadImage);
    }

    // Only activate the new slot once flash verification succeeds.
    let mut updater = OtaUpdater::new(flash, pt_buf).map_err(|_| OtaError::Flash)?;
    updater.activate_next_partition().map_err(|_| OtaError::Flash)?;
    updater.set_current_ota_state(OtaImageState::New).map_err(|_| OtaError::Flash)?;
    Ok(())
}
