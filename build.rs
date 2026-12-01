fn main() {
    // Bin only: on the [build] rustflags it would reach every link and appear twice.
    println!("cargo:rustc-link-arg-bins=-Tlinkall.x");
    // A trained "Odysseus" (git-ignored) replaces the public "Okay Nabu" when present.
    println!("cargo::rustc-check-cfg=cfg(have_odysseus)");
    println!("cargo:rerun-if-changed=models/odysseus/odysseus.rs");
    println!("cargo:rerun-if-changed=models/odysseus/odysseus.bin");
    if std::path::Path::new("models/odysseus/odysseus.rs").exists() {
        println!("cargo:rustc-cfg=have_odysseus");
    }
}
