#![no_std]
#![no_main]

use esp_backtrace as _;
use esp_hal::dma_rx_stream_buffer;
use esp_hal::gpio::{Level, Output, OutputConfig};
use esp_hal::i2s::master::{Channels, DataFormat, I2s, TdmConfig};
use esp_hal::time::Rate;
use esp_println::Printer;

esp_bootloader_esp_idf::esp_app_desc!();

const HEX: &[u8; 16] = b"0123456789abcdef";

#[esp_hal::main]
fn main() -> ! {
    let p = esp_hal::init(esp_hal::Config::default());
    let _on13 = Output::new(p.GPIO13, Level::High, OutputConfig::default());
    let _on12 = Output::new(p.GPIO12, Level::High, OutputConfig::default());

    // INMP441: 24-bit samples in 32-bit Philips I2S slots, L/R tied to GND -> left slot
    let i2s = I2s::new(
        p.I2S0,
        p.DMA_CH0,
        TdmConfig::new_tdm_philips()
            .with_sample_rate(Rate::from_hz(16_000))
            .with_data_format(DataFormat::Data32Channel32)
            .with_channels(Channels::STEREO),
    )
    .unwrap();
    let rx = i2s.i2s_rx.with_bclk(p.GPIO11).with_ws(p.GPIO10).with_din(p.GPIO9).build();
    let mut t = rx.read(dma_rx_stream_buffer!(4 * 4092, 1024)).map_err(|e| e.0).unwrap();

    // record 4 s of the left channel into RAM, then dump it as hex between markers; repeat
    static mut REC: [u16; 4 * 16_000] = [0; 4 * 16_000];
    let rec = unsafe { &mut *core::ptr::addr_of_mut!(REC) };
    let mut buf = [0u8; 1024];
    loop {
        let mut n = 0;
        while n < rec.len() {
            let want = t.available_bytes().min(buf.len()) & !7; // whole L+R frames only
            let got = t.pop(&mut buf[..want]);
            for f in buf[..got].chunks_exact(8) {
                if n < rec.len() {
                    rec[n] = (u32::from_le_bytes([f[0], f[1], f[2], f[3]]) >> 16) as u16;
                    n += 1;
                }
            }
        }
        Printer::write_bytes(b"START\n");
        for c in rec.chunks(64) {
            let mut out = [0u8; 64 * 5];
            for (i, s) in c.iter().enumerate() {
                for k in 0..4 {
                    out[i * 5 + k] = HEX[(s >> (12 - 4 * k) & 0xf) as usize];
                }
                out[i * 5 + 4] = b'\n';
            }
            Printer::write_bytes(&out[..c.len() * 5]);
        }
        Printer::write_bytes(b"END\n");
        // drain samples that piled up while dumping
        while t.available_bytes() > 0 {
            let want = t.available_bytes().min(buf.len());
            t.pop(&mut buf[..want]);
        }
    }
}
