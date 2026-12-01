//! Everything that doesn't touch hardware, tested on the host (`just test`).
#![cfg_attr(not(test), no_std)]

pub mod http;
pub mod state;
pub mod audio;
pub mod wake;
