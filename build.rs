fn main() {
    // Bin only: on the [build] rustflags it would reach every link and appear twice.
    println!("cargo:rustc-link-arg-bins=-Tlinkall.x");
}
