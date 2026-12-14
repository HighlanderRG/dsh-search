use reqwest::{Client, redirect::Policy};
use std::net::{IpAddr, SocketAddr};
use std::time::Duration;
use tokio::time::timeout;
use url::Url;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Failure {
    Unavailable,
    Limited,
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

#[derive(Clone, Copy)]
pub enum Error {
    Unavailable,
    Backoff(u64),
}

pub async fn download(url: Url) -> Result<serde_json::Value, Error> {
    timeout(Duration::from_secs(5), get(url))
        .await
        .unwrap_or(Err(Error::Unavailable))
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
        .map_err(|_| bad)?;
    let status = response.status().as_u16();
    let retry = response
        .headers()
        .get("retry-after")
        .and_then(|v| v.to_str().ok());
    if matches!(status, 403 | 429) || (status == 503 && retry.is_some()) {
        let delay = retry
            .and_then(|v| {
                v.parse::<u64>().ok().or_else(|| {
                    httpdate::parse_http_date(v)
                        .ok()?
                        .duration_since(std::time::SystemTime::now())
                        .ok()
                        .map(|d| d.as_secs() + 1)
                })
            })
            .unwrap_or(0);
        return Err(Error::Backoff(delay.max(if status == 403 {
            3600
        } else {
            60
        })));
    }
    if response.status().as_u16() != 200
        || response.content_length().is_some_and(|n| n > limit as u64)
        || !response
            .headers()
            .get("content-type")
            .and_then(|x| x.to_str().ok())
            .is_some_and(|x| x.split(';').next() == Some("application/json"))
    {
        return Err(bad);
    }
    let mut body = Vec::new();
    while let Some(part) = response.chunk().await.map_err(|_| bad)? {
        if body.len() + part.len() > limit {
            return Err(bad);
        }
        body.extend_from_slice(&part);
    }
    serde_json::from_slice(&body).map_err(|_| bad)
}

#[cfg(test)]
mod tests {
    use super::*;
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
