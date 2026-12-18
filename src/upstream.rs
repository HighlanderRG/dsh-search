use reqwest::{Client, redirect::Policy};
use std::net::{IpAddr, SocketAddr};
use std::time::{Duration, SystemTime};
use tokio::time::timeout;
use url::Url;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Failure {
    Unavailable,
    Timeout,
    Deadline,
    InvalidResponse,
    Limited(u64),
    Busy,
    Invalid,
}

// Only IPv4 egress to the operator-approved search APIs. Reject fake DNS ranges as well.
fn public_v4(ip: IpAddr) -> bool {
    let IpAddr::V4(v) = ip else { return false };
    !matches!(
        v.octets(),
        [0 | 10 | 127 | 224..=255, ..]
            | [100, 64..=127, ..]
            | [169, 254, ..]
            | [172, 16..=31, ..]
            | [192, 0, 0 | 2, _]
            | [192, 88, 99, _]
            | [192, 168, ..]
            | [198, 18 | 19, ..]
            | [198, 51, 100, _]
            | [203, 0, 113, _]
    )
}

#[derive(Clone, Copy, Debug)]
pub enum Error {
    Unavailable,
    Timeout,
    InvalidResponse,
    Backoff(u64),
}

fn transport_error(error: reqwest::Error) -> Error {
    if error.is_timeout() {
        Error::Timeout
    } else {
        Error::Unavailable
    }
}

pub fn ceil_seconds(duration: Duration) -> u64 {
    duration
        .as_secs()
        .saturating_add(u64::from(duration.subsec_nanos() != 0))
}

fn backoff(status: u16, retry: Option<&str>, now: SystemTime) -> Option<u64> {
    let floor = match status {
        403 => 3600,
        429 => 60,
        503 if retry.is_some() => 60,
        _ => return None,
    };
    let seconds = retry.and_then(|v| {
        v.parse::<u64>().ok().or_else(|| {
            let duration = httpdate::parse_http_date(v)
                .ok()?
                .duration_since(now)
                .ok()?;
            Some(ceil_seconds(duration))
        })
    });
    Some(seconds.unwrap_or_default().max(floor))
}

pub async fn download(url: Url) -> Result<serde_json::Value, Error> {
    timeout(Duration::from_secs(5), get(url))
        .await
        .unwrap_or(Err(Error::Timeout))
}

async fn get(url: Url) -> Result<serde_json::Value, Error> {
    let bad = Error::Unavailable;
    let limit = 512 * 1024;
    let host = url.host_str().ok_or(bad)?;
    let addresses: Vec<SocketAddr> = tokio::net::lookup_host((host, 443))
        .await
        .map_err(|_| bad)?
        .filter(|s| public_v4(s.ip()))
        .take(4)
        .collect();
    if addresses.is_empty() {
        return Err(bad);
    }
    // No implicit proxy, second DNS lookup, redirects, provider keys or cookie jar.
    let client = Client::builder()
        .user_agent(concat!(
            "DSH-Search/",
            env!("CARGO_PKG_VERSION"),
            " (https://github.com/HighlanderRG/dsh-search)"
        ))
        .https_only(true)
        .no_proxy()
        .redirect(Policy::none())
        .resolve_to_addrs(host, &addresses)
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(5))
        .build()
        .map_err(|_| bad)?;
    let mut response = client
        .get(url)
        .header("Accept", "application/json")
        .send()
        .await
        .map_err(transport_error)?;
    let status = response.status().as_u16();
    let retry = response
        .headers()
        .get("retry-after")
        .and_then(|v| v.to_str().ok());
    if let Some(delay) = backoff(status, retry, SystemTime::now()) {
        return Err(Error::Backoff(delay));
    }
    if status != 200 {
        return Err(bad);
    }
    if response.content_length().is_some_and(|n| n > limit as u64)
        || !response
            .headers()
            .get("content-type")
            .and_then(|x| x.to_str().ok())
            .is_some_and(|x| x.split(';').next() == Some("application/json"))
    {
        return Err(Error::InvalidResponse);
    }
    let mut body = Vec::new();
    while let Some(part) = response.chunk().await.map_err(transport_error)? {
        if body.len() + part.len() > limit {
            return Err(Error::InvalidResponse);
        }
        body.extend_from_slice(&part);
    }
    serde_json::from_slice(&body).map_err(|_| Error::InvalidResponse)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn retry_after_has_a_floor_and_uses_server_clock() {
        let now = std::time::UNIX_EPOCH + Duration::from_secs(1700000000);
        let date = httpdate::fmt_http_date(now + Duration::from_secs(75));
        assert_eq!(backoff(403, None, now), Some(3600));
        assert_eq!(backoff(429, Some("2"), now), Some(60));
        assert_eq!(backoff(429, Some("120"), now), Some(120));
        assert_eq!(backoff(503, Some(&date), now), Some(75));
        assert_eq!(backoff(503, None, now), None);
    }
    #[test]
    fn restrict_egress() {
        for ip in [
            "127.0.0.1",
            "0.1.1.1",
            "169.254.169.254",
            "10.29.0.1",
            "172.30.0.1",
            "198.18.2.3",
            "100.65.0.2",
            "::1",
            "::ffff:10.1.1.1",
            "224.1.1.1",
        ] {
            assert!(!public_v4(ip.parse().unwrap()));
        }
        assert!(public_v4("93.184.216.34".parse().unwrap()));
    }
}
