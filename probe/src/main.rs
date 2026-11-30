use serde::Serialize;
use std::env;
use std::io::Read;
use std::time::{Duration, Instant};

const DEFAULT_URL: &str = "https://my.ippure.com/v1/info";
const DEFAULT_TIMEOUT_MS: u64 = 8000;
const MAX_BODY_BYTES: u64 = 256 * 1024;
const USER_AGENT: &str = "daozai-ippure-probe/1.0";

#[derive(Debug, Clone, PartialEq, Eq)]
struct ProbeArgs {
    url: String,
    timeout_ms: u64,
}

#[derive(Debug, Serialize, PartialEq, Eq)]
struct ProbeResult {
    ok: bool,
    http_status: Option<u16>,
    body: Option<String>,
    error: Option<String>,
    latency_ms: u64,
}

fn parse_args<I>(args: I) -> Result<ProbeArgs, String>
where
    I: IntoIterator<Item = String>,
{
    let mut url = DEFAULT_URL.to_string();
    let mut timeout_ms = DEFAULT_TIMEOUT_MS;
    let mut iter = args.into_iter();
    // Skip argv[0]
    let _ = iter.next();

    while let Some(arg) = iter.next() {
        match arg.as_str() {
            "--url" => {
                let val = iter
                    .next()
                    .ok_or_else(|| "missing value for --url".to_string())?;
                if val.trim().is_empty() {
                    return Err("--url cannot be empty".to_string());
                }
                url = val;
            }
            "--timeout-ms" => {
                let val = iter
                    .next()
                    .ok_or_else(|| "missing value for --timeout-ms".to_string())?;
                let parsed: u64 = val
                    .parse()
                    .map_err(|_| format!("invalid --timeout-ms: {val}"))?;
                if parsed == 0 {
                    return Err("--timeout-ms must be > 0".to_string());
                }
                timeout_ms = parsed;
            }
            "--help" | "-h" => {
                return Err(format!(
                    "Usage: ippure-lighthouse-probe [--url <URL>] [--timeout-ms <MS>] (default: {DEFAULT_URL}, {DEFAULT_TIMEOUT_MS}ms)"
                ));
            }
            other => {
                return Err(format!("unknown argument: {other}"));
            }
        }
    }

    Ok(ProbeArgs { url, timeout_ms })
}

fn read_body_limited(resp: ureq::Response) -> Result<String, String> {
    let mut limited = resp.into_reader().take(MAX_BODY_BYTES);
    let mut buf = Vec::new();
    limited
        .read_to_end(&mut buf)
        .map_err(|e| format!("read_body_failed: {e}"))?;
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

fn run_probe(args: &ProbeArgs) -> ProbeResult {
    let start = Instant::now();
    // ureq::AgentBuilder does NOT read system/env proxies unless explicitly enabled.
    // This ensures Lighthouse's per-exe whitelist routes the connection directly.
    let timeout = Duration::from_millis(args.timeout_ms);
    let agent = ureq::AgentBuilder::new()
        .timeout_connect(timeout)
        .timeout_read(timeout)
        .timeout(timeout)
        .try_proxy_from_env(false)
        .user_agent(USER_AGENT)
        .build();

    let call = agent
        .get(&args.url)
        .set("Accept", "application/json")
        .call();

    let latency_ms = start.elapsed().as_millis() as u64;

    match call {
        Ok(resp) => {
            let status = resp.status();
            match read_body_limited(resp) {
                Ok(body) => ProbeResult {
                    ok: (200..300).contains(&status),
                    http_status: Some(status),
                    body: Some(body),
                    error: None,
                    latency_ms,
                },
                Err(err) => ProbeResult {
                    ok: false,
                    http_status: Some(status),
                    body: None,
                    error: Some(err),
                    latency_ms,
                },
            }
        }
        Err(ureq::Error::Status(status, resp)) => {
            let body = read_body_limited(resp).ok();
            ProbeResult {
                ok: false,
                http_status: Some(status),
                body,
                error: Some(format!("http_status_{status}")),
                latency_ms,
            }
        }
        Err(ureq::Error::Transport(transport)) => ProbeResult {
            ok: false,
            http_status: None,
            body: None,
            error: Some(transport.to_string()),
            latency_ms,
        },
    }
}

fn main() {
    let result = match parse_args(env::args()) {
        Ok(args) => run_probe(&args),
        Err(err) => ProbeResult {
            ok: false,
            http_status: None,
            body: None,
            error: Some(err),
            latency_ms: 0,
        },
    };
    let line = serde_json::to_string(&result).unwrap_or_else(|_| {
        r#"{"ok":false,"http_status":null,"body":null,"error":"serialize_failed","latency_ms":0}"#
            .to_string()
    });
    println!("{line}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::net::TcpListener;
    use std::thread;

    fn spawn_mock_http(status_line: &'static str, content_type: &'static str, body: &'static str, delay_ms: u64) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind mock server");
        let addr = listener.local_addr().expect("local addr");
        thread::spawn(move || {
            if let Ok((mut stream, _)) = listener.accept() {
                let mut req_buf = [0u8; 1024];
                let _ = stream.read(&mut req_buf);
                if delay_ms > 0 {
                    thread::sleep(Duration::from_millis(delay_ms));
                }
                let resp = format!(
                    "HTTP/1.1 {status_line}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(resp.as_bytes());
                let _ = stream.flush();
            }
        });
        format!("http://{addr}/v1/info")
    }

    #[test]
    fn test_parse_args_defaults() {
        let args = parse_args(vec!["probe".to_string()]).unwrap();
        assert_eq!(args.url, DEFAULT_URL);
        assert_eq!(args.timeout_ms, DEFAULT_TIMEOUT_MS);
    }

    #[test]
    fn test_parse_args_custom() {
        let args = parse_args(vec![
            "probe".to_string(),
            "--url".to_string(),
            "http://127.0.0.1:8080/test".to_string(),
            "--timeout-ms".to_string(),
            "2500".to_string(),
        ])
        .unwrap();
        assert_eq!(args.url, "http://127.0.0.1:8080/test");
        assert_eq!(args.timeout_ms, 2500);
    }

    #[test]
    fn test_parse_args_invalid_timeout() {
        let err = parse_args(vec![
            "probe".to_string(),
            "--timeout-ms".to_string(),
            "0".to_string(),
        ])
        .unwrap_err();
        assert!(err.contains("> 0"));
    }

    #[test]
    fn test_run_probe_200_json() {
        let payload = r#"{"ip":"192.0.2.4","fraudScore":8,"isResidential":true,"isBroadcast":false}"#;
        let url = spawn_mock_http("200 OK", "application/json", payload, 0);
        let res = run_probe(&ProbeArgs {
            url,
            timeout_ms: 2000,
        });
        assert!(res.ok);
        assert_eq!(res.http_status, Some(200));
        assert_eq!(res.body.as_deref(), Some(payload));
        assert_eq!(res.error, None);
    }

    #[test]
    fn test_run_probe_429_preserves_status_and_body() {
        let url = spawn_mock_http("429 Too Many Requests", "text/html", "<html>rate limited</html>", 0);
        let res = run_probe(&ProbeArgs {
            url,
            timeout_ms: 2000,
        });
        assert!(!res.ok);
        assert_eq!(res.http_status, Some(429));
        assert_eq!(res.body.as_deref(), Some("<html>rate limited</html>"));
        assert_eq!(res.error.as_deref(), Some("http_status_429"));
    }

    #[test]
    fn test_run_probe_timeout() {
        let url = spawn_mock_http("200 OK", "application/json", "{}", 400);
        let res = run_probe(&ProbeArgs {
            url,
            timeout_ms: 80,
        });
        assert!(!res.ok);
        assert_eq!(res.http_status, None);
        assert!(res.error.is_some());
    }

    #[test]
    fn test_json_output_single_line() {
        let res = ProbeResult {
            ok: true,
            http_status: Some(200),
            body: Some("{\"ip\":\"192.0.2.4\"}".to_string()),
            error: None,
            latency_ms: 42,
        };
        let line = serde_json::to_string(&res).unwrap();
        assert!(!line.contains('\n'));
        assert!(line.contains("\"http_status\":200"));
        assert!(line.contains("\"latency_ms\":42"));
    }
}
