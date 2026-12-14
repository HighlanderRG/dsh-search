mod upstream;
mod web;

use axum::{
    Json, Router,
    extract::{DefaultBodyLimit, State, rejection::JsonRejection},
    http::{HeaderMap, StatusCode, header},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use hyper::server::conn::http1;
use hyper_util::{rt::TokioIo, service::TowerToHyperService};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::sync::Arc;
use std::time::Duration;
use subtle::ConstantTimeEq;
use tokio::{
    net::TcpListener,
    sync::{Mutex, Semaphore},
    time::timeout,
};
use tokio_rustls::{
    TlsAcceptor,
    rustls::{
        ServerConfig,
        pki_types::{CertificateDer, PrivateKeyDer, pem::PemObject},
    },
};
use upstream::Failure;
use url::{Host, Url};

const ADDRESS: &str = "127.0.0.1:18763";
const MAX_RESULTS: usize = 6;
const MAX_OUTPUT: usize = 7200;

#[derive(Clone, Copy, PartialEq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
enum Mode {
    Auto,
    Explicit,
    Off,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    mode: Mode,
    web_engines: Vec<web::Engine>,
    max_results: usize,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Https {
    hostname: String,
    clients: std::collections::BTreeMap<String, String>,
    cert: String,
    key: String,
}

struct Service {
    host: String,
    secrets: Vec<Vec<u8>>,
    mode: Mode,
    max_results: usize,
    web: Arc<Mutex<web::Web>>,
}

#[derive(Clone, Deserialize, Serialize)]
struct Source {
    url: String,
    title: String,
    snippet: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Query {
    query: String,
    max_results: Option<usize>,
}

#[derive(Serialize)]
struct ResultList {
    sources: Vec<Source>,
    truncated: bool,
}

fn clean(text: &str, limit: usize) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .filter(|c| {
            !c.is_control() && !matches!(*c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
        })
        .take(limit)
        .collect()
}

fn safe_url(raw: &str) -> Option<String> {
    if raw.len() > 640 || raw.contains(['\\', '\n', '\r', '\t']) {
        return None;
    }
    let mut url = Url::parse(raw).ok()?;
    if !matches!(url.scheme(), "https" | "http")
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return None;
    }
    let Host::Domain(domain) = url.host()? else {
        return None;
    };
    let domain = domain.trim_end_matches('.');
    if !domain.contains('.')
        || [
            "localhost",
            "local",
            "internal",
            "lan",
            "home",
            "arpa",
            "onion",
            "localhost.localdomain",
            "nip.io",
            "sslip.io",
        ]
        .iter()
        .any(|d| domain == *d || domain.ends_with(&format!(".{d}")))
    {
        return None;
    }
    if !matches!(
        domain,
        "docs.python.org" | "www.postgresql.org" | "doc.rust-lang.org"
    ) {
        url.set_fragment(None);
    }
    if url.query().is_some() {
        let pairs: Vec<_> = url
            .query_pairs()
            .filter(|(k, _)| {
                let k = k.to_ascii_lowercase();
                !k.starts_with("utm_")
                    && !matches!(
                        k.as_str(),
                        "gclid" | "fbclid" | "yclid" | "mc_cid" | "mc_eid"
                    )
            })
            .map(|(k, v)| (k.into_owned(), v.into_owned()))
            .collect();
        url.set_query(None);
        if !pairs.is_empty() {
            url.query_pairs_mut().extend_pairs(pairs);
        }
    }
    let link = url.to_string();
    (link.len() <= 512).then_some(link)
}

fn dedup(items: Vec<Source>) -> Vec<Source> {
    let mut seen = HashSet::new();
    items
        .into_iter()
        .filter_map(|s| {
            let url = safe_url(&s.url)?;
            let key = url
                .split_once("://")?
                .1
                .trim_start_matches("www.")
                .trim_end_matches('/')
                .to_owned();
            if !seen.insert(key) {
                return None;
            }
            Some(Source {
                url,
                title: clean(&s.title, 110),
                snippet: clean(&s.snippet, 180),
            })
        })
        .take(MAX_RESULTS + 1)
        .collect()
}

fn output(mut sources: Vec<Source>, limit: usize) -> ResultList {
    let mut truncated = sources.len() > limit;
    sources.truncate(limit);
    while !sources.is_empty()
        && serde_json::to_vec(&sources).map_or(usize::MAX, |v| v.len()) > MAX_OUTPUT
    {
        sources.pop();
        truncated = true;
    }
    ResultList { sources, truncated }
}

fn route(raw: &str, mode: Mode) -> Result<String, Failure> {
    if raw.chars().any(|c| c.is_control()) || raw.chars().count() > 256 {
        return Err(Failure::Invalid);
    }
    let s = clean(raw, 256);
    // Never silently forward requests explicitly intended for a local index.
    if mode == Mode::Off || s.starts_with("local:") {
        return Err(Failure::Invalid);
    }
    let q = match s.strip_prefix("web:") {
        Some(q) => q.trim(),
        None if mode == Mode::Auto => s.as_str(),
        None => return Err(Failure::Invalid),
    };
    if q.is_empty() || q.starts_with("local:") {
        return Err(Failure::Invalid);
    }
    {
        let lowered = q.to_lowercase();
        if [
            "bearer ",
            "api_key=",
            "apikey=",
            "password=",
            "token=",
            "-----begin ",
            ":\\",
            "/home/",
            "/root/",
            "/users/",
            "sk-",
        ]
        .iter()
        .any(|s| lowered.contains(s))
            || q.contains('@')
            || q.split_whitespace()
                .any(|x| x.len() >= 32 && x.bytes().all(|c| c.is_ascii_hexdigit()))
        {
            return Err(Failure::Invalid);
        }
    }
    Ok(q.to_string())
}

impl Service {
    async fn answer(&self, request: Query) -> Result<ResultList, Failure> {
        let limit = request.max_results.unwrap_or(4).min(self.max_results);
        if limit == 0 {
            return Err(Failure::Invalid);
        }
        let q = route(&request.query, self.mode)?;
        let mut web = timeout(Duration::from_secs(5), self.web.lock())
            .await
            .map_err(|_| Failure::Busy)?;
        let items = web.search(&q).await?;
        Ok(output(items, limit))
    }
}

fn auth(headers: &HeaderMap, state: &Service) -> bool {
    let Some(token) = headers.get(header::AUTHORIZATION) else {
        return false;
    };
    !headers.contains_key(header::ORIGIN)
        && headers
            .get(header::HOST)
            .is_some_and(|h| h == state.host.as_str())
        && bool::from(state.secrets.iter().fold(subtle::Choice::from(0), |ok, s| {
            ok | token.as_bytes().ct_eq(s)
        }))
}

async fn health(State(state): State<Arc<Service>>, h: HeaderMap) -> Response {
    if !auth(&h, &state) {
        return StatusCode::UNAUTHORIZED.into_response();
    }
    Json(serde_json::json!({"service":"dsh-search","version":env!("CARGO_PKG_VERSION"),"mode":state.mode,
        "storage":false})).into_response()
}
async fn search(
    State(state): State<Arc<Service>>,
    h: HeaderMap,
    payload: Result<Json<Query>, JsonRejection>,
) -> Response {
    if !auth(&h, &state) {
        return StatusCode::UNAUTHORIZED.into_response();
    }
    let Ok(Json(req)) = payload else {
        return StatusCode::BAD_REQUEST.into_response();
    };
    let res = timeout(Duration::from_secs(12), state.answer(req)).await;
    match res {
        Ok(Ok(reply)) => ([(header::CACHE_CONTROL, "no-store")], Json(reply)).into_response(),
        Ok(Err(Failure::Invalid)) => StatusCode::BAD_REQUEST.into_response(),
        Ok(Err(Failure::Limited | Failure::Busy)) => StatusCode::TOO_MANY_REQUESTS.into_response(),
        _ => StatusCode::SERVICE_UNAVAILABLE.into_response(),
    }
}

async fn run() -> Result<(), ()> {
    let path = std::path::PathBuf::from(std::env::var_os("CREDENTIALS_DIRECTORY").ok_or(())?);
    let token = std::fs::read_to_string(path.join("token")).map_err(|_| ())?;
    let token = token.trim();
    if token.len() != 64 || !token.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(());
    }
    let cfg: Config =
        serde_json::from_slice(&std::fs::read(path.join("config.json")).map_err(|_| ())?)
            .map_err(|_| ())?;
    if !(1..=MAX_RESULTS).contains(&cfg.max_results) {
        return Err(());
    }
    let web = Arc::new(Mutex::new(web::Web::new(cfg.web_engines)?));
    let app = |host: String, tokens: Vec<&str>| {
        let state = Arc::new(Service {
            host,
            secrets: tokens
                .into_iter()
                .map(|secret| format!("Bearer {secret}").into_bytes())
                .collect(),
            mode: cfg.mode,
            max_results: cfg.max_results,
            web: web.clone(),
        });
        Router::new()
            .route("/health", get(health))
            .route("/v1/search", post(search))
            .layer(DefaultBodyLimit::max(2048))
            .with_state(state)
    };
    let local = listen(ADDRESS, app(ADDRESS.to_owned(), vec![token]), None);
    let secure: Option<Https> =
        serde_json::from_slice(&std::fs::read(path.join("https.json")).map_err(|_| ())?)
            .map_err(|_| ())?;
    if let Some(tls) = secure {
        if !(1..=32).contains(&tls.clients.len())
            || tls
                .clients
                .values()
                .any(|v| v.len() != 64 || !v.bytes().all(|c| c.is_ascii_hexdigit()) || v == token)
        {
            return Err(());
        }
        let cert = CertificateDer::from_pem_slice(tls.cert.as_bytes()).map_err(|_| ())?;
        let key = PrivateKeyDer::from_pem_slice(tls.key.as_bytes()).map_err(|_| ())?;
        let config = ServerConfig::builder()
            .with_no_client_auth()
            .with_single_cert(vec![cert], key)
            .map_err(|_| ())?;
        let acceptor = TlsAcceptor::from(Arc::new(config));
        let remote = listen(
            "0.0.0.0:18764",
            app(
                format!("{}:18764", tls.hostname),
                tls.clients.values().map(String::as_str).collect(),
            ),
            Some(acceptor),
        );
        tokio::select! { result=local=>result, result=remote=>result }
    } else {
        local.await
    }
}

async fn listen(address: &str, app: Router, acceptor: Option<TlsAcceptor>) -> Result<(), ()> {
    let socket = TcpListener::bind(address).await.map_err(|_| ())?;
    // Independent capacity keeps local health checks available when remote slots are busy.
    let slots = Arc::new(Semaphore::new(8));
    loop {
        let permit = slots.clone().acquire_owned().await.map_err(|_| ())?;
        let (stream, addr) = socket.accept().await.map_err(|_| ())?;
        if acceptor.is_none() && !addr.ip().is_loopback() {
            continue;
        }
        let svc = TowerToHyperService::new(app.clone());
        let tls = acceptor.clone();
        tokio::spawn(async move {
            let _slot = permit;
            let mut http = http1::Builder::new();
            http.keep_alive(false).max_buf_size(16384);
            if let Some(tls) = tls {
                if let Ok(Ok(stream)) = timeout(Duration::from_secs(4), tls.accept(stream)).await {
                    let _ = timeout(
                        Duration::from_secs(15),
                        http.serve_connection(TokioIo::new(stream), svc),
                    )
                    .await;
                }
            } else {
                let _ = timeout(
                    Duration::from_secs(15),
                    http.serve_connection(TokioIo::new(stream), svc),
                )
                .await;
            }
        });
    }
}
#[tokio::main(worker_threads = 2)]
async fn main() {
    std::panic::set_hook(Box::new(|_| {}));
    if run().await.is_err() {
        eprintln!("dsh-search: startup or listener failure");
        std::process::exit(1)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn engines_are_opt_in_and_restricted() {
        let cfg: Config =
            serde_json::from_str(include_str!("../deploy/config.json.example")).unwrap();
        assert!(web::Web::new(cfg.web_engines).is_ok());
        assert!(serde_json::from_str::<web::Engine>("\"http://localhost\"").is_err());
    }
    #[test]
    fn reject_local_and_unsafe_links() {
        for u in [
            "file:///etc/hosts",
            "http://127.1/",
            "http://0x7f000001/",
            "https://[::1]/",
            "http://user@site.org/",
            "http://a.localhost./",
            "http://a.internal",
            "https://a.org:8080/",
        ] {
            assert!(safe_url(u).is_none())
        }
    }
    #[test]
    fn deduplicate_and_compact() {
        let src = |url: &str| Source {
            url: url.to_string(),
            title: "test".repeat(145),
            snippet: "ю".repeat(900),
        };
        let rows = dedup(vec![
            src("https://example.org/a?utm_medium=x#test"),
            src("http://www.example.org/a/"),
            src("https://example.org/b"),
        ]);
        assert_eq!(rows.len(), 2);
        let out = output(rows, 1);
        assert!(out.truncated);
        assert_eq!(out.sources[0].url, "https://example.org/a");
        assert_eq!(out.sources[0].snippet.chars().count(), 180);
    }
    #[test]
    fn modes_are_fail_closed() {
        assert!(route("local: sample", Mode::Auto).is_err());
        assert!(route("sample", Mode::Explicit).is_err());
        assert!(route("web: sample", Mode::Off).is_err());
        assert_eq!(route("web: sample", Mode::Explicit).unwrap(), "sample");
        assert!(route("one\ntwo", Mode::Auto).is_err());
        assert!(route(&"q".repeat(257), Mode::Auto).is_err());
        assert!(route("password=sample", Mode::Auto).is_err());
        assert!(route(" ", Mode::Auto).is_err());
    }
}
