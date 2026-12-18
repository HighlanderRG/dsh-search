//! Process-wide counters. No queries, client identifiers, URLs or response bodies.
use crate::upstream::{Error, ceil_seconds};
use crate::web::Engine;
use serde::Serialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::time::{Duration, Instant};

#[derive(Default, Serialize)]
struct Counts {
    attempts: u64,
    ok: u64,
    timeouts: u64,
    unavailable: u64,
    invalid_responses: u64,
    limited: u64,
    skipped: u64,
    last_ms: u64,
    max_ms: u64,
    total_ms: u64,
    retry_after_s: u64,
    #[serde(skip)]
    next: Option<Instant>,
}

// Separate from the async search queue. Only a fixed number of engine counters
// are accessed under this lock, never DNS, HTTP or other asynchronous work.
#[derive(Default)]
pub struct Stats {
    engines: Mutex<BTreeMap<Engine, Counts>>,
    queue_busy: AtomicU64,
    request_timeouts: AtomicU64,
}

impl Stats {
    pub fn new(engines: &[Engine]) -> Self {
        Self {
            engines: Mutex::new(engines.iter().map(|&e| (e, Counts::default())).collect()),
            ..Self::default()
        }
    }

    pub fn queue_busy(&self) {
        self.queue_busy.fetch_add(1, Relaxed);
    }

    pub fn request_timeout(&self) {
        self.request_timeouts.fetch_add(1, Relaxed);
    }

    pub fn reserve(&self, engine: Engine, gap: u64) -> Result<(), Instant> {
        let mut engines = self.engines.lock().unwrap();
        let item = engines.get_mut(&engine).unwrap();
        let now = Instant::now();
        if let Some(until) = item.next.filter(|t| *t > now) {
            item.skipped += 1;
            return Err(until);
        }
        item.attempts += 1;
        item.next = Some(now + Duration::from_secs(gap));
        Ok(())
    }

    pub fn finish(
        &self,
        engine: Engine,
        elapsed: Duration,
        error: Option<Error>,
    ) -> Option<Instant> {
        let mut engines = self.engines.lock().unwrap();
        let item = engines.get_mut(&engine).unwrap();
        item.last_ms = elapsed.as_millis() as u64;
        item.max_ms = item.max_ms.max(item.last_ms);
        item.total_ms = item.total_ms.saturating_add(item.last_ms);
        match error {
            None => item.ok += 1,
            Some(Error::Timeout) => item.timeouts += 1,
            Some(Error::Unavailable) => item.unavailable += 1,
            Some(Error::InvalidResponse) => item.invalid_responses += 1,
            Some(Error::Backoff(seconds)) => {
                item.limited += 1;
                let now = Instant::now();
                item.next = Some(
                    now.checked_add(Duration::from_secs(seconds))
                        .unwrap_or(now + Duration::from_secs(315360000)),
                );
                return item.next;
            }
        }
        None
    }

    pub fn snapshot(&self) -> Value {
        let mut engines = self.engines.lock().unwrap();
        let now = Instant::now();
        for item in engines.values_mut() {
            item.retry_after_s = item
                .next
                .map_or(0, |t| ceil_seconds(t.saturating_duration_since(now)));
        }
        json!({
            "queue_busy": self.queue_busy.load(Relaxed),
            "request_timeouts": self.request_timeouts.load(Relaxed),
            "engines": *engines,
        })
    }
}
