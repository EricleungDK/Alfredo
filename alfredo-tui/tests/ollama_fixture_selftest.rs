//! The Ollama fixture's own tests. They live here, not in `ollama_fixture/mod.rs`:
//! every test binary that uses the fixture includes that module, so tests inside it
//! were built and run once per binary and listed a dozen times by
//! `cargo test -- --list`, which the mech-review R0 census cannot match to one
//! source test.
mod ollama_fixture;

use ollama_fixture::{done, endpoint, reserve, serve, serve_at};
use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    thread,
    time::Duration,
};

#[cfg(test)]
mod tests {
    use super::*;

    fn get(endpoint: &str) -> String {
        let mut stream = TcpStream::connect(endpoint.trim_start_matches("http://")).unwrap();
        stream
            .write_all(b"GET /api/tags HTTP/1.1\r\nHost: fixture\r\n\r\n")
            .unwrap();
        let mut reply = String::new();
        stream.read_to_string(&mut reply).unwrap();
        reply
    }

    #[test]
    fn serve_survives_another_listener_taking_the_reserved_port() {
        let squatter = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = squatter.local_addr().unwrap();
        let fixture = serve(addr, |_, _| done("ok"));
        assert_ne!(fixture.endpoint, endpoint(addr));
        assert!(get(&fixture.endpoint).contains("200 OK"));
        drop(squatter);
    }

    #[test]
    fn serve_binds_the_reserved_port_when_it_is_still_free() {
        let addr = reserve();
        let fixture = serve(addr, |_, _| done("ok"));
        assert_eq!(fixture.endpoint, endpoint(addr));
        assert!(get(&fixture.endpoint).contains("200 OK"));
    }

    #[test]
    fn serve_at_waits_for_a_port_that_is_released_shortly() {
        // The test owns the port from the start: binding port 0 hands us a free
        // one atomically. `reserve()` here would close the port and then rebind
        // it, and a parallel test could take it in between (issue #373).
        let squatter = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = squatter.local_addr().unwrap();
        let release = thread::spawn(move || {
            thread::sleep(Duration::from_millis(200));
            drop(squatter);
        });
        let fixture = serve_at(addr, |_, _| done("ok"));
        release.join().unwrap();
        assert_eq!(fixture.endpoint, endpoint(addr));
        assert!(get(&fixture.endpoint).contains("200 OK"));
    }
}
