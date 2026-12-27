//! Runs the benchmark scenarios against the clogd crate and writes the results as JSON.
//!
//!     cargo run --release -- [--scenarios=FILE] [--out=FILE] [--version=TEXT] [--quick]

use std::alloc::{GlobalAlloc, Layout, System};
use std::borrow::Cow;
use std::collections::HashMap;
use std::hint::black_box;
use std::sync::atomic::{AtomicIsize, Ordering};
use std::time::Instant;

use clogd::{Config, ConfigBuilder, Profile, Record};
use serde::Deserialize;
use serde_json::{json, Value};

/// Counts the bytes in use, for the memory of a loaded configuration.
struct Counting;

static IN_USE: AtomicIsize = AtomicIsize::new(0);

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        IN_USE.fetch_add(layout.size() as isize, Ordering::Relaxed);
        System.alloc(layout)
    }
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        IN_USE.fetch_sub(layout.size() as isize, Ordering::Relaxed);
        System.dealloc(ptr, layout)
    }
    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
        IN_USE.fetch_add(
            new_size as isize - layout.size() as isize,
            Ordering::Relaxed,
        );
        System.realloc(ptr, layout, new_size)
    }
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

#[derive(Deserialize)]
struct Scenarios {
    scenarios: Vec<Scenario>,
}

#[derive(Deserialize)]
struct Scenario {
    name: String,
    profiles: String,
    sink: String,
    env: Vec<(String, String)>,
    records: Vec<ScenarioRecord>,
    baseline: Option<Baseline>,
}

#[derive(Deserialize)]
struct ScenarioRecord {
    channel: String,
    level: u8,
    #[serde(default)]
    message: String,
    #[serde(default)]
    fields: HashMap<String, String>,
    allowed: bool,
}

#[derive(Deserialize)]
struct Baseline {
    default: u8,
    channels: HashMap<String, u8>,
}

impl Record for ScenarioRecord {
    fn channel(&self) -> &str {
        &self.channel
    }
    fn level(&self) -> u8 {
        self.level
    }
    fn message(&self) -> Cow<'_, str> {
        Cow::Borrowed(&self.message)
    }
    fn field(&self, path: &str) -> Option<Cow<'_, str>> {
        self.fields.get(path).map(|v| Cow::Borrowed(v.as_str()))
    }
}

/// Times `batch`, which runs an operation `n` times, and returns nanoseconds per operation.
///
/// The batch size is calibrated so that one round takes about `target_ns`; the result is the
/// median and the fastest of `rounds` rounds, after one round to warm up.
fn measure(mut batch: impl FnMut(u64), target_ns: f64, rounds: usize) -> Value {
    let mut n: u64 = 1;
    let mut elapsed;
    loop {
        let t = Instant::now();
        batch(n);
        elapsed = t.elapsed().as_nanos() as f64;
        if elapsed >= target_ns / 8.0 || n >= 1 << 30 {
            break;
        }
        n *= 2;
    }
    n = ((n as f64 * target_ns / elapsed.max(1.0)).ceil() as u64).max(1);
    batch(n);
    let mut times: Vec<f64> = (0..rounds)
        .map(|_| {
            let t = Instant::now();
            batch(n);
            t.elapsed().as_nanos() as f64 / n as f64
        })
        .collect();
    times.sort_by(|a, b| a.total_cmp(b));
    json!({
        "ns_median": round2(times[rounds / 2]),
        "ns_min": round2(times[0]),
        "iterations": n,
        "rounds": rounds,
    })
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn with(mut v: Value, scenario: &str, operation: &str) -> Value {
    let o = v.as_object_mut().expect("an object");
    o.insert("scenario".into(), scenario.into());
    o.insert("operation".into(), operation.into());
    v
}

fn cpu() -> String {
    std::fs::read_to_string("/proc/cpuinfo")
        .ok()
        .and_then(|info| {
            info.lines()
                .find(|l| l.starts_with("model name"))
                .and_then(|l| l.split_once(':'))
                .map(|(_, m)| m.trim().to_string())
        })
        .unwrap_or_default()
}

fn main() {
    let mut scenarios_file = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../scenarios/scenarios.json"
    )
    .to_string();
    let mut out: Option<String> = None;
    let mut version = "unknown".to_string();
    let mut quick = false;
    for arg in std::env::args().skip(1) {
        match arg.split_once('=') {
            Some(("--scenarios", v)) => scenarios_file = v.into(),
            Some(("--out", v)) => out = Some(v.into()),
            Some(("--version", v)) => version = v.into(),
            None if arg == "--quick" => quick = true,
            _ => {
                eprintln!("Unknown argument {arg}");
                std::process::exit(2);
            }
        }
    }
    let (target_ns, rounds) = if quick { (5e6, 3) } else { (1e8, 7) };

    let text = std::fs::read_to_string(&scenarios_file).expect("the scenarios file");
    let doc: Value = serde_json::from_str(&text).expect("JSON");
    // env is an object in the file; keep its order.
    let mut doc = doc;
    for s in doc["scenarios"].as_array_mut().expect("scenarios") {
        let env: Vec<Value> = s["env"]
            .as_object()
            .expect("env")
            .iter()
            .map(|(k, v)| json!([k, v]))
            .collect();
        s["env"] = Value::Array(env);
    }
    let scenarios: Scenarios = serde_json::from_value(doc).expect("the scenario format");

    let mut results = Vec::new();
    let mut failures = Vec::new();
    for s in &scenarios.scenarios {
        let name = s.name.as_str();
        let profiles: &[Profile] = if s.profiles == "core" {
            &[Profile::Core]
        } else {
            &[
                Profile::Core,
                Profile::Fields,
                Profile::Patterns,
                Profile::Spans,
            ]
        };
        let builder: ConfigBuilder = Config::builder().env(s.env.clone()).profiles(profiles);
        let config = match builder.clone().build() {
            Ok(c) => c,
            Err(e) => {
                failures.push(format!("{name}: {e}"));
                continue;
            }
        };
        let Some(filter) = config.filter(&s.sink) else {
            failures.push(format!("{name}: no filter for sink {}", s.sink));
            continue;
        };

        // The decisions must be right before the timing counts.
        for (i, r) in s.records.iter().enumerate() {
            let allows = filter.allows(r);
            let may = filter.may_allow(r.level, &r.channel);
            if allows != r.allowed || (allows && !may) {
                failures.push(format!(
                    "{name}: record {i} ({}, {}): allows {allows}, may_allow {may}, expected {}",
                    r.channel, r.level, r.allowed
                ));
            }
        }
        if let Some(b) = &s.baseline {
            for (i, r) in s.records.iter().enumerate() {
                if (r.level >= *b.channels.get(&r.channel).unwrap_or(&b.default)) != r.allowed {
                    failures.push(format!(
                        "{name}: the baseline decides record {i} differently"
                    ));
                }
            }
        }

        // 64 records, repeated from the scenario's, so that i & 63 picks one.
        let recs: Vec<&ScenarioRecord> = (0..64).map(|i| &s.records[i % s.records.len()]).collect();
        let levels: Vec<u8> = recs.iter().map(|r| r.level).collect();
        let channels: Vec<&str> = recs.iter().map(|r| r.channel.as_str()).collect();

        results.push(with(
            measure(
                |n| {
                    for _ in 0..n {
                        black_box(black_box(&builder).clone().build().ok());
                    }
                },
                target_ns,
                rounds,
            ),
            name,
            "load",
        ));
        results.push(with(
            measure(
                |n| {
                    let mut k = 0u64;
                    for i in 0..n as usize {
                        k += filter.allows(black_box(recs[i & 63])) as u64;
                    }
                    black_box(k);
                },
                target_ns,
                rounds,
            ),
            name,
            "allows",
        ));
        results.push(with(
            measure(
                |n| {
                    let mut k = 0u64;
                    for i in 0..n as usize {
                        k += filter
                            .may_allow(black_box(levels[i & 63]), black_box(channels[i & 63]))
                            as u64;
                    }
                    black_box(k);
                },
                target_ns,
                rounds,
            ),
            name,
            "may_allow",
        ));
        if let Some(b) = &s.baseline {
            results.push(with(
                measure(
                    |n| {
                        let mut k = 0u64;
                        for i in 0..n as usize {
                            let min = *b
                                .channels
                                .get(black_box(channels[i & 63]))
                                .unwrap_or(&b.default);
                            k += (black_box(levels[i & 63]) >= min) as u64;
                        }
                        black_box(k);
                    },
                    target_ns,
                    rounds,
                ),
                name,
                "baseline",
            ));
        }

        let before = IN_USE.load(Ordering::Relaxed);
        let loaded = builder.clone().build();
        let bytes = IN_USE.load(Ordering::Relaxed) - before;
        drop(loaded);
        results.push(json!({ "scenario": name, "operation": "memory", "bytes": bytes }));
    }

    if !failures.is_empty() {
        eprintln!(
            "Wrong decisions, so no timings:\n  {}",
            failures.join("\n  ")
        );
        std::process::exit(1);
    }

    let cpu = cpu();
    let machine = if cpu.is_empty() {
        format!("{} {}", std::env::consts::OS, std::env::consts::ARCH)
    } else {
        format!("{} {}, {cpu}", std::env::consts::OS, std::env::consts::ARCH)
    };
    let document = json!({
        "format": 1,
        "implementation": "clogd-rust",
        "language": "Rust",
        "version": version,
        "runtime": env!("BENCH_RUSTC"),
        "machine": machine,
        "date": date(),
        "quick": quick,
        "results": results,
    });
    let text = serde_json::to_string_pretty(&document).expect("JSON") + "\n";
    match out {
        Some(path) => std::fs::write(path, text).expect("the output file"),
        None => print!("{text}"),
    }
}

/// The current UTC time as 2026-12-27T19:00:00Z, without a date crate.
fn date() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let (days, rem) = (secs.div_euclid(86_400), secs.rem_euclid(86_400));
    // Howard Hinnant's civil_from_days.
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!(
        "{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z",
        rem / 3600,
        rem % 3600 / 60,
        rem % 60
    )
}
