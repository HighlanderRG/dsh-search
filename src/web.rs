use crate::stats::Stats;
use crate::{
    Source,
    upstream::{self, Error, Failure},
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::sync::Arc;
use std::time::Instant;
use tokio::task::JoinSet;
use url::Url;

#[derive(Debug, Clone, Copy, Hash, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Engine {
    Freeserp,
    Searchgo,
    Github,
    Crates,
    Wiby,
    #[serde(rename = "mwmbl-v2")]
    Mwmbl,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Kind {
    General,
    Issues,
    Repo,
    Crate,
    Sites,
    Classic,
    Mwmbl,
}

fn has(q: &str, values: &[&str]) -> bool {
    q.split(|c: char| !c.is_alphanumeric())
        .any(|w| values.contains(&w))
}

impl Engine {
    fn request(self, q: &str) -> Option<(Kind, Url)> {
        let lower = q.to_lowercase();
        let rust = has(
            &lower,
            &[
                "rust",
                "crates",
                "crate",
                "tokio",
                "cargo",
                "axum",
                "serde",
                "rustls",
                "rustc",
                "крейты",
            ],
        );
        let issue = has(
            &lower,
            &[
                "error",
                "exception",
                "panic",
                "bug",
                "issue",
                "issues",
                "ошибка",
                "баг",
                "traceback",
                "failed",
            ],
        );
        let (kind, base, phrase) = match self {
            Self::Freeserp => {
                // For compound BSL identifiers the exact symbol is more selective than the platform prefix.
                let symbol = q.split_once(' ').filter(|(p, rest)| {
                    matches!(p.to_lowercase().as_str(), "1с" | "1c")
                        && rest.contains('.')
                        && !rest.contains(' ')
                });
                (
                    Kind::General,
                    "https://freeserp.ai/api.php?index=web&size=16",
                    symbol.map_or(q, |(_, s)| s),
                )
            }
            Self::Github if issue => (
                Kind::Issues,
                "https://api.github.com/search/issues?per_page=6",
                q.strip_prefix("issue ").unwrap_or(q),
            ),
            Self::Github
                if rust
                    || has(
                        &lower,
                        &[
                            "python",
                            "pyton",
                            "github",
                            "bsl",
                            "репозиторий",
                            "плагин",
                            "библиотека",
                            "пакет",
                            "library",
                            "repo",
                            "sqlalchemy",
                            "django",
                            "fastapi",
                            "postgresql",
                            "sql",
                        ],
                    )
                    || lower.contains("repo:") =>
            {
                (
                    Kind::Repo,
                    "https://api.github.com/search/repositories?per_page=6",
                    q,
                )
            }
            Self::Crates if rust => (
                Kind::Crate,
                "https://crates.io/api/v1/crates?per_page=6",
                q.strip_prefix("rust ")
                    .or_else(|| q.strip_prefix("Rust "))
                    .unwrap_or(q),
            ),
            Self::Searchgo if q.chars().count() <= 200 => {
                (Kind::Sites, "https://searchgo.ru/api/v1/search/", q)
            }
            Self::Wiby => (Kind::Classic, "https://wiby.me/json/", q),
            Self::Mwmbl => (Kind::Mwmbl, "https://api.mwmbl.org/api/v2/search/", q),
            _ => return None,
        };
        let mut url = Url::parse(base).ok()?;
        if kind == Kind::Issues {
            url.query_pairs_mut()
                .append_pair("q", &format!("{phrase} is:issue"));
        } else {
            url.query_pairs_mut().append_pair("q", phrase);
        }
        Some((kind, url))
    }

    fn gap(self) -> u64 {
        match self {
            Self::Github => 7,
            Self::Searchgo | Self::Mwmbl | Self::Crates => 2,
            _ => 1,
        }
    }
}

fn parse(kind: Kind, data: &Value) -> Option<Vec<Source>> {
    let (rows, url, title, snip) = match kind {
        Kind::General if data["ok"] == true => (&data["results"], "url", "title", "snippet"),
        Kind::General => return None,
        Kind::Repo => (&data["items"], "html_url", "full_name", "description"),
        Kind::Issues => (&data["items"], "html_url", "title", "state"),
        Kind::Crate => (&data["crates"], "id", "name", "description"),
        Kind::Sites => (&data["data"], "url", "title", "description"),
        Kind::Classic => (data, "URL", "Title", "Snippet"),
        Kind::Mwmbl => (&data["results"], "url", "title", "content"),
    };
    Some(
        rows.as_array()?
            .iter()
            .take(20)
            .filter_map(|row| {
                let raw = row[url].as_str()?;
                let url = if kind == Kind::Crate {
                    if raw.is_empty()
                        || !raw
                            .bytes()
                            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
                    {
                        return None;
                    }
                    format!("https://crates.io/crates/{raw}")
                } else {
                    raw.to_owned()
                };
                let mut title = crate::clean(row[title].as_str()?, 110);
                if title.is_empty() {
                    return None;
                }
                if kind == Kind::Classic {
                    title = format!("{} · https://wiby.me/", crate::clean(&title, 84));
                }
                let snippet = crate::clean(row[snip].as_str().unwrap_or_default(), 180);
                Some(Source {
                    url,
                    title,
                    snippet,
                })
            })
            .collect(),
    )
}

fn rank(q: &str, sets: Vec<(Kind, Vec<Source>)>) -> Vec<Source> {
    let low = q.to_lowercase();
    let terms: Vec<_> = low
        .split(|c: char| !c.is_alphanumeric() && c != '_')
        .filter(|s| {
            s.chars().count() > 2
                && ![
                    "как",
                    "для",
                    "что",
                    "the",
                    "and",
                    "или",
                    "пример",
                    "документация",
                ]
                .contains(s)
        })
        .take(12)
        .collect();
    let mut ranked = Vec::new();
    for (kind, rows) in sets {
        for (i, s) in rows.into_iter().enumerate() {
            let Some(url) = crate::safe_url(&s.url).and_then(|u| Url::parse(&u).ok()) else {
                continue;
            };
            let host = url
                .host_str()
                .unwrap_or_default()
                .trim_start_matches("www.");
            let text = format!("{} {} {}", s.title, s.snippet, s.url).to_lowercase();
            let matched = terms.iter().filter(|w| text.contains(**w)).count() as i32;
            if matched == 0 && !terms.is_empty() && kind != Kind::General {
                continue;
            }
            let trusted = matches!(
                host,
                "docs.python.org"
                    | "doc.rust-lang.org"
                    | "docs.rs"
                    | "postgresql.org"
                    | "sqlite.org"
                    | "learn.microsoft.com"
                    | "v8.1c.ru"
                    | "its.1c.ru"
                    | "1c-syntax.github.io"
                    | "1c-dn.com"
            );
            let title = s.title.to_lowercase();
            let precise = terms
                .iter()
                .any(|w| title == *w || (w.len() >= 5 && title.contains(*w)));
            let base = match kind {
                Kind::General => 30,
                Kind::Crate if precise => 42,
                Kind::Issues => 30,
                Kind::Repo | Kind::Crate => 17,
                _ => 8,
            };
            let score = base
                + 10 * matched
                + if trusted && matched > 0 { 15 } else { 0 }
                + if precise { 10 } else { 0 }
                - i as i32 * 2;
            ranked.push((score, s));
        }
    }
    ranked.sort_by(|(a, x), (b, y)| b.cmp(a).then_with(|| x.url.cmp(&y.url)));
    crate::dedup(ranked.into_iter().map(|(_, s)| s).collect())
}

pub struct Web {
    engines: Vec<Engine>,
    pub stats: Arc<Stats>,
}
impl Web {
    pub fn new(engines: Vec<Engine>) -> Result<Self, ()> {
        if engines.is_empty() || engines.iter().collect::<HashSet<_>>().len() != engines.len() {
            return Err(());
        }
        Ok(Self {
            stats: Arc::new(Stats::new(&engines)),
            engines,
        })
    }
    pub async fn search(&mut self, q: &str) -> Result<Vec<Source>, Failure> {
        self.search_with(q, upstream::download).await
    }

    async fn search_with<F>(
        &mut self,
        q: &str,
        download: impl Fn(Url) -> F,
    ) -> Result<Vec<Source>, Failure>
    where
        F: Future<Output = Result<Value, Error>> + Send + 'static,
    {
        let mut jobs = JoinSet::new();
        let mut pauses = Vec::new();
        for &e in &self.engines {
            let Some((kind, url)) = e.request(q) else {
                continue;
            };
            if let Err(until) = self.stats.reserve(e, e.gap()) {
                pauses.push(until);
                continue;
            }
            let request = download(url);
            let stats = self.stats.clone();
            jobs.spawn(async move {
                let started = Instant::now();
                let result = request
                    .await
                    .and_then(|data| parse(kind, &data).ok_or(Error::InvalidResponse));
                let pause = stats.finish(e, started.elapsed(), result.as_ref().err().copied());
                (kind, result, pause)
            });
        }
        let mut sets = vec![];
        let mut failure = None;
        while let Some(done) = jobs.join_next().await {
            match done {
                Ok((kind, Ok(items), _)) => sets.push((kind, items)),
                Ok((_, Err(Error::Backoff(_)), Some(until))) => pauses.push(until),
                Ok((_, Err(Error::Timeout), _)) => failure = Some(Failure::Timeout),
                Ok((_, Err(Error::InvalidResponse), _)) if failure != Some(Failure::Timeout) => {
                    failure = Some(Failure::InvalidResponse)
                }
                _ => {
                    failure.get_or_insert(Failure::Unavailable);
                }
            }
        }
        if !sets.is_empty() {
            return Ok(rank(q, sets));
        }
        // An optional paused engine must not turn a live engine's timeout into
        // a long global cooldown. Report 429 only if all routes were limited.
        if let Some(error) = failure {
            return Err(error);
        }
        if let Some(until) = pauses.into_iter().min() {
            return Err(Failure::Limited(
                upstream::ceil_seconds(until.saturating_duration_since(Instant::now())).max(1),
            ));
        }
        Err(Failure::Unavailable)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::time::Duration;
    #[test]
    fn only_approved_queries() {
        let (_, u) = Engine::Freeserp
            .request("1С ТаблицаЗначений.НайтиСтроки")
            .unwrap();
        assert_eq!(
            u.query_pairs().last().unwrap().1,
            "ТаблицаЗначений.НайтиСтроки"
        );
        let (_, u) = Engine::Freeserp.request("a&next=http://localhost").unwrap();
        assert_eq!(u.host_str(), Some("freeserp.ai"));
        assert_eq!(u.query_pairs().count(), 3);
        assert!(Engine::Crates.request("SQL").is_none());
        assert_eq!(
            Engine::Github.request("issue tokio panic").unwrap().0,
            Kind::Issues
        );
    }
    #[test]
    fn isolated_limits() {
        let web = Web::new(vec![Engine::Github, Engine::Freeserp]).unwrap();
        web.stats
            .finish(Engine::Github, Duration::ZERO, Some(Error::Backoff(3600)));
        assert!(web.stats.reserve(Engine::Freeserp, 1).is_ok());
        assert!(Web::new(vec![Engine::Freeserp, Engine::Freeserp]).is_err());
    }
    #[tokio::test]
    async fn failures_and_pauses_remain_distinct_and_private() {
        for (upstream, expected, counter) in [
            (Err(Error::Timeout), Failure::Timeout, "timeouts"),
            (Err(Error::Unavailable), Failure::Unavailable, "unavailable"),
            (
                Err(Error::InvalidResponse),
                Failure::InvalidResponse,
                "invalid_responses",
            ),
            (
                Ok(json!({"ok":false,"message":"private-body"})),
                Failure::InvalidResponse,
                "invalid_responses",
            ),
            (Err(Error::Backoff(90)), Failure::Limited(90), "limited"),
        ] {
            let mut web = Web::new(vec![Engine::Freeserp]).unwrap();
            let status = web.stats.clone();
            let reply = web
                .search_with("private-query", |_| std::future::ready(upstream.clone()))
                .await;
            assert_eq!(reply.err(), Some(expected));
            let data = status.snapshot();
            let engine = &data["engines"]["freeserp"];
            assert_eq!(engine["attempts"], 1);
            assert_eq!(engine[counter], 1);
            assert!(!data.to_string().contains("private"));
            if counter == "limited" {
                assert_eq!(engine["retry_after_s"], 90);
                let retry = web
                    .search_with("another", |_| std::future::ready(Err(Error::Unavailable)))
                    .await;
                assert_eq!(retry.err(), Some(Failure::Limited(90)));
                let stats = status.snapshot();
                assert_eq!(stats["engines"]["freeserp"]["attempts"], 1);
                assert_eq!(stats["engines"]["freeserp"]["skipped"], 1);
            }
        }
    }
    #[tokio::test]
    async fn partial_success_survives_and_earliest_cooldown_wins() {
        let mut web = Web::new(vec![Engine::Freeserp, Engine::Github]).unwrap();
        let data = json!({"ok":true,"results":[{"title":"SQL","url":"https://example.org/sql"}]});
        let items = web
            .search_with("SQL", |url| {
                std::future::ready(if url.host_str() == Some("api.github.com") {
                    Err(Error::Backoff(120))
                } else {
                    Ok(data.clone())
                })
            })
            .await
            .unwrap();
        assert_eq!(items.len(), 1);
        let stats = web.stats.snapshot();
        assert_eq!(stats["engines"]["freeserp"]["ok"], 1);
        assert_eq!(stats["engines"]["github"]["limited"], 1);
        web.stats
            .finish(Engine::Freeserp, Duration::ZERO, Some(Error::Backoff(60)));
        let retry = web
            .search_with("SQL", |_| std::future::ready(Err(Error::Unavailable)))
            .await;
        assert_eq!(retry.err(), Some(Failure::Limited(60)));
    }

    #[tokio::test]
    async fn a_paused_optional_engine_does_not_hide_a_timeout() {
        let mut web = Web::new(vec![Engine::Freeserp, Engine::Github]).unwrap();
        web.stats
            .finish(Engine::Github, Duration::ZERO, Some(Error::Backoff(3600)));
        let reply = web
            .search_with("SQL", |_| std::future::ready(Err(Error::Timeout)))
            .await;
        assert_eq!(reply.err(), Some(Failure::Timeout));
        let stats = web.stats.snapshot();
        assert_eq!(stats["engines"]["freeserp"]["timeouts"], 1);
        assert_eq!(stats["engines"]["github"]["skipped"], 1);
    }
    #[test]
    fn compact_results() {
        let rows = parse(
            Kind::General,
            &json!({"ok":true,"results":[
            {"url":"http://127.0.0.1/","title":"test"},
            {"url":"https://example.org/","title":"sample"},
            {"url":"https://docs.python.org/3/library/asyncio.html","title":"Python asyncio"}]}),
        )
        .unwrap();
        let hits = rank("python asyncio", vec![(Kind::General, rows)]);
        assert_eq!(hits.len(), 2);
        assert!(hits[0].url.contains("docs.python.org"));
        assert!(parse(Kind::General, &json!({"ok":false})).is_none());
        let w = parse(
            Kind::Classic,
            &json!([{"URL":"https://example.org","Title":"sample"}]),
        )
        .unwrap();
        assert!(w[0].title.contains("https://wiby.me/"));
    }
}
