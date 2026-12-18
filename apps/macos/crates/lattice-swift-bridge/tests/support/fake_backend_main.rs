use std::io::{self, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};

fn main() -> io::Result<()> {
    // The process intentionally ignores all uv arguments. It is only a local fixture for the
    // bridge's app-owned process lifecycle and never contacts a model or the network.
    let listener = TcpListener::bind("127.0.0.1:8000")?;
    println!("fake backend listening on 127.0.0.1:8000");
    for stream in listener.incoming() {
        match stream {
            Ok(stream) => {
                if let Err(error) = serve(stream) {
                    eprintln!("fake backend request error: {error}");
                }
            }
            Err(error) => eprintln!("fake backend accept error: {error}"),
        }
    }
    Ok(())
}

fn serve(mut stream: TcpStream) -> io::Result<()> {
    let mut request = Vec::with_capacity(1024);
    let mut chunk = [0_u8; 512];
    while !request.windows(4).any(|window| window == b"\r\n\r\n") {
        let read = stream.read(&mut chunk)?;
        if read == 0 {
            return Ok(());
        }
        request.extend_from_slice(&chunk[..read]);
        if request.len() > 16 * 1024 {
            break;
        }
    }
    let first_line = request
        .split(|byte| *byte == b'\n')
        .next()
        .and_then(|line| std::str::from_utf8(line).ok())
        .unwrap_or_default();
    let (status, body) = if first_line.starts_with("GET /health ") {
        ("200 OK", r#"{"status":"ok"}"#)
    } else if first_line.starts_with("GET /runs ") {
        ("200 OK", r#"{"runs":[]}"#)
    } else {
        ("404 Not Found", r#"{"detail":"not found"}"#)
    };
    write!(
        stream,
        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    )?;
    stream.shutdown(Shutdown::Both)
}
