use crate::native_messages as msg;
use reqwest::{redirect::Policy, Client};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{collections::{HashMap, HashSet}, time::Duration};
use crate::api_budget::ApiBudget;

const API: &str = "https://api.cloudflare.com/client/v4";
const PAGE_LIMIT: usize = 50;
// Cloudflare Pages can reject query list options with error 8000024.
// Discover the first page using the plain API path, then follow result_info.

fn cloudflare_failure(status: reqwest::StatusCode, body: &[u8]) -> String {
    // Never copy arbitrary API error text: messages can contain resource URLs
    // and account information. A bounded numeric code is safe and actionable.
    let code = serde_json::from_slice::<Value>(body).ok()
        .and_then(|json| json.get("errors")?.as_array()?.iter()
            .find_map(|error| error.get("code").and_then(Value::as_u64)));
    if let Some(code) = code {
        format!("Cloudflare HTTP {} (code {code})", status.as_u16())
    } else {
        format!("Cloudflare HTTP {}", status.as_u16())
    }
}

fn pages_page_path(path: &str, page: usize) -> String {
    if page == 1 { return path.to_owned(); }
    let delimiter = if path.contains('?') { '&' } else { '?' };
    format!("{path}{delimiter}page={page}")
}

/// Cloudflare timestamps are RFC3339; compare parsed instants, not the
/// textual timezone offset or assumed response order.
fn latest_pages_deployment(result: &Value) -> Option<&Value> {
    // Verify an explicit environment even when the API was filtered.
    // Never let a newer preview override the last production attempt.
    result.as_array()?.iter()
        .filter(|deployment| {
            let env = str_field(deployment, "environment");
            env.is_empty() || env == "production"
        })
        .max_by_key(|deployment| {
            chrono::DateTime::parse_from_rfc3339(str_field(deployment, "created_on")).ok()
        })
}

fn scoped_provider_warning(provider: &str, error: &str, scope: &str) -> String {
    // Authentication/scope errors can be identified by HTTP 403. HTTP 400
    // is a bad request and must never blame a token scope without evidence.
    if error.contains("HTTP 403") {
        format!("{provider}: {error} (check {scope})")
    } else {
        format!("{provider}: {error}")
    }
}
const MAX_RESOURCES_PER_TYPE: usize = 256;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Resource {
    pub key: String,
    pub name: String,
    pub kind: String,
    pub status: String,
    pub changed_at: String,
    pub attempt_id: String,
    pub url: String,
    pub detail: String,
}

fn valid_name(input: &str) -> bool {
    !input.is_empty()
        && input.len() <= 128
        && input
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
}

fn valid_uuid(value: &str) -> bool {
    value.len() == 36 && value.bytes().enumerate().all(|(i, byte)| {
        if matches!(i, 8 | 13 | 18 | 23) { byte == b'-' }
        else { byte.is_ascii_hexdigit() }
    })
}

fn str_field<'a>(value: &'a Value, key: &str) -> &'a str {
    value.get(key).and_then(Value::as_str).unwrap_or("")
}

fn first_time<'a>(value: &'a Value, fields: &[&str]) -> &'a str {
    fields.iter().map(|field| str_field(value, field))
        .find(|timestamp| !timestamp.is_empty()).unwrap_or("")
}

fn worker_event_time(build: &Value) -> &str {
    match str_field(build, "status") {
        "stopped" => first_time(build, &["stopped_on", "modified_on", "created_on"]),
        "running" => first_time(build, &["running_on", "modified_on", "created_on"]),
        "initializing" => first_time(build, &["initializing_on", "modified_on", "created_on"]),
        _ => first_time(build, &["created_on", "modified_on"]),
    }
}

fn pages_event_time(deployment: &Value) -> &str {
    let stage = &deployment["latest_stage"];
    let latest = match str_field(stage, "status") {
        "active" | "idle" => first_time(stage, &["started_on", "ended_on"]),
        _ => first_time(stage, &["ended_on", "started_on"]),
    };
    if !latest.is_empty() { latest }
    else { first_time(deployment, &["modified_on", "created_on"]) }
}

fn parse_worker_scripts(result: &Value) -> Result<Vec<Value>, String> {
    result.as_array()
        .cloned()
        .ok_or_else(|| msg::CF_WORKER_LIST.into())
}

// A new in-progress attempt must turn a previously failed resource yellow.
pub fn worker_state(build: &Value) -> &'static str {
    match str_field(build, "status") {
        "queued" | "initializing" | "running" => "deploying",
        "stopped" => match str_field(build, "build_outcome") {
            "success" => "healthy",
            "fail" | "cancelled" | "terminated" => "failed",
            _ => "unknown",
        },
        _ => "unknown",
    }
}

pub fn pages_state(deployment: &Value) -> &'static str {
    if deployment.get("is_skipped").and_then(Value::as_bool) == Some(true) {
        return "unknown";
    }
    let status = deployment
        .get("latest_stage")
        .and_then(|stage| stage.get("status"))
        .and_then(Value::as_str)
        .unwrap_or("");
    match status {
        "active" | "idle" => "deploying",
        "success" => "healthy",
        "failure" => "failed",
        _ => "unknown",
    }
}

fn deployed_after_build(deployment: &Value, build: &Value) -> bool {
    let deployed = chrono::DateTime::parse_from_rfc3339(str_field(deployment, "created_on"));
    let built = chrono::DateTime::parse_from_rfc3339(str_field(build, "created_on"));
    matches!((deployed, built), (Ok(deployed), Ok(built)) if deployed > built)
}

#[derive(Debug, PartialEq, Eq)]
struct WorkerAttempt {
    status: &'static str,
    attempt_id: String,
    changed_at: String,
    detail: &'static str,
}

// The latest attempt wins. The active Worker deployment endpoint returns
// versions SERVING traffic, not the state of a more recent pending build.
// A pull-request build is a preview, not a production attempt.
// Do not assume that a Worker's production branch is always named main.
fn production_worker_build(build: Option<&Value>) -> Option<&Value> {
    build.filter(|attempt| {
        str_field(&attempt["build_trigger_metadata"], "build_trigger_source") != "pull_request"
    })
}

fn select_worker_attempt(
    build: Option<&Value>,
    active: Option<&Value>,
    builds_available: bool,
) -> WorkerAttempt {
    let (status, id, time, detail) = if !builds_available {
        ("unknown", "", "", msg::DETAIL_BUILDS_UNAVAILABLE)
    } else if let (Some(deployed), Some(build)) = (active, build) {
        if deployed_after_build(deployed, build) {
            ("healthy", str_field(deployed, "id"), str_field(deployed, "created_on"), msg::DETAIL_WORKER_DEPLOYMENT)
        } else {
            (worker_state(build), str_field(build, "build_uuid"), worker_event_time(build), msg::DETAIL_WORKERS_BUILD)
        }
    } else if let Some(build) = build {
        (worker_state(build), str_field(build, "build_uuid"), worker_event_time(build), msg::DETAIL_WORKERS_BUILD)
    } else if let Some(deployed) = active {
        ("healthy", str_field(deployed, "id"), str_field(deployed, "created_on"), msg::DETAIL_WORKER_DEPLOYMENT)
    } else {
        ("unknown", "", "", msg::DETAIL_NO_WORKER_DEPLOYMENT)
    };
    WorkerAttempt {
        status,
        attempt_id: id.to_owned(),
        changed_at: time.to_owned(),
        detail,
    }
}

pub struct Cloudflare {
    http: Client,
    api_root: String,
}

/// Account-local, in-memory scan progress. The sorted catalog makes the
/// rotation independent of provider ordering; no credentials or persisted state.
#[derive(Default)]
pub struct DetailCursor {
    workers: usize,
    pages: usize,
}

fn rotate_rows<T>(rows: &mut [T], cursor: &mut usize, selected: usize) {
    if rows.is_empty() || selected >= rows.len() {
        *cursor = 0;
        return;
    }
    let start = *cursor % rows.len();
    rows.rotate_left(start);
    *cursor = (start + selected) % rows.len();
}

/// Reserve the downstream analytics and zone budgets before selecting details.
/// A worker costs one deployment request plus at most one build batch per 20.
fn detail_counts(workers: usize, pages: usize, mut available: usize) -> (usize, usize) {
    let (mut w, mut p) = (0, 0);
    loop {
        let before = (w, p);
        let worker_cost = 1 + usize::from(w % 20 == 0);
        if w < workers && available >= worker_cost {
            w += 1;
            available -= worker_cost;
        }
        if p < pages && available > 0 {
            p += 1;
            available -= 1;
        }
        if before == (w, p) { return (w, p); }
    }
}

#[cfg(test)]
mod detail_rotation_tests {
    use super::*;

    #[test]
    fn bounded_allocation_is_fair_at_catalog_and_budget_boundaries() {
        for workers in [0, 1, 19, 20, 21, 128, 256] {
            for pages in [0, 1, 128, 256] {
                for available in 0..=120 {
                    let (w, p) = detail_counts(workers, pages, available);
                    assert!(w <= workers && p <= pages);
                    assert!(w + w.div_ceil(20) + p <= available);
                    if workers > 0 && pages > 0 && available >= 3 {
                        assert!(w > 0 && p > 0);
                    }
                }
            }
        }
        let (w,p) = detail_counts(256,256,6);
        let mut cursor = DetailCursor::default();
        let mut workers_seen = HashSet::new();
        let mut pages_seen = HashSet::new();
        for _ in 0..256 {
            let mut workers: Vec<usize> = (0..256).collect();
            let mut pages: Vec<usize> = (0..256).collect();
            rotate_rows(&mut workers, &mut cursor.workers, w);
            rotate_rows(&mut pages, &mut cursor.pages, p);
            workers_seen.extend(workers[..w].iter().copied());
            pages_seen.extend(pages[..p].iter().copied());
        }
        assert_eq!(workers_seen.len(),256);
        assert_eq!(pages_seen.len(),256);
    }
}

fn deferred_resource(account: &str, name: &str, kind: &str) -> Resource {
    let url = if kind == "worker" {
        format!("https://dash.cloudflare.com/{account}/workers/services/view/{name}/production")
    } else {
        format!("https://dash.cloudflare.com/{account}/pages/view/{name}")
    };
    Resource { key: format!("{kind}:{name}"), name: name.into(), kind: kind.into(),
        status: "unknown".into(), changed_at: String::new(), attempt_id: String::new(),
        detail: msg::DATA_STALE.into(), url }
}

pub struct Discovery {
    pub resources: Vec<Resource>,
    pub complete: bool,
    pub workers_complete: bool,
    pub pages_complete: bool,
    pub deferred: HashSet<String>,
    /// Sanitized endpoint labels + HTTP status only, never request URLs,
    /// resource names, account IDs, response bodies or credentials.
    pub warnings: Vec<String>,
}

impl Cloudflare {
    pub fn new() -> Result<Self, String> {
        let http = Client::builder()
            .redirect(Policy::none())
            .timeout(Duration::from_secs(20))
            .user_agent("CFVigil/0.1.0")
            .build()
            .map_err(|_| msg::CF_BUILDER_INIT.to_string())?;
        Ok(Self { http, api_root: API.to_owned() })
    }


    // Integration fixtures use a loopback-only server and the REAL get(),
    // list_paginated(), discovery and global request budget. The override is
    // unavailable to production builds and never accepts a user-supplied URL.
    #[cfg(test)]
    fn fixture(api_root: String) -> Self {
        let http = Client::builder().redirect(Policy::none()).no_proxy()
            .timeout(Duration::from_secs(5)).build().unwrap();
        Self { http, api_root }
    }

    async fn get(&self, token: &str, path: &str, budget: &ApiBudget) -> Result<(Value, usize), String> {
        budget.check()?;
        let mut response = self
            .http
            .get(format!("{}{path}", self.api_root))
            .bearer_auth(token)
            .send()
            .await
            .map_err(|_| msg::CF_NETWORK.to_string())?;
        budget.observe(&response);
        let status = response.status();
        if !status.is_success() {
            // Read only a small bounded Cloudflare error body; use its numeric
            // code, never echo potentially sensitive free-form messages.
            let mut failure_body = Vec::new();
            while let Some(chunk) = response.chunk().await
                .map_err(|_| format!("Cloudflare HTTP {}", status.as_u16()))?
            {
                if failure_body.len() + chunk.len() > 8192 { break; }
                failure_body.extend_from_slice(&chunk);
            }
            return Err(cloudflare_failure(status, &failure_body));
        }
        let bytes = response
            .bytes()
            .await
            .map_err(|_| msg::CF_READ.to_string())?;
        if bytes.len() > 2 * 1024 * 1024 {
            return Err(msg::CF_TOO_LARGE.into());
        }
        let body: Value = serde_json::from_slice(&bytes)
            .map_err(|_| msg::CF_BAD_JSON.to_string())?;
        if body.get("success") != Some(&Value::Bool(true)) {
            return Err(msg::CF_UNSUCCESSFUL.into());
        }
        let pages = body
            .pointer("/result_info/total_pages")
            .and_then(Value::as_u64)
            .unwrap_or(1) as usize;
        Ok((body["result"].clone(), pages))
    }

    // Worker Scripts List is NOT a paginated endpoint. Do not supply
    // page/per_page parameters that are not in its documented contract.
    async fn list_workers(&self, token: &str, base: &str, budget: &ApiBudget) -> Result<Vec<Value>, String> {
        let (result, _) = self.get(token, &format!("{base}/workers/scripts"), budget).await?;
        let scripts = parse_worker_scripts(&result)?;
        if scripts.len() > MAX_RESOURCES_PER_TYPE {
            return Err(msg::CF_WORKERS_TOO_MANY.into());
        }
        Ok(scripts)
    }

    async fn list_paginated(
        &self,
        token: &str,
        path: &str,
        budget: &ApiBudget,
    ) -> Result<Vec<Value>, String> {
        // Do not add page=1/per_page to the initial request: the live Pages
        // API returned 8000024 (invalid list options) with those parameters.
        let (first, total_pages) = self.get(token, path, budget).await?;
        let items = first.as_array().ok_or_else(|| msg::CF_LIST_FORMAT.to_string())?;
        if items.len() > MAX_RESOURCES_PER_TYPE {
            return Err(msg::CF_PAGES_TOO_MANY.into());
        }
        if total_pages > PAGE_LIMIT {
            return Err(msg::CF_PAGES_PAGINATION.into());
        }
        let mut output = items.clone();
        for page in 2..=total_pages {
            let url = pages_page_path(path, page);
            let (result, _) = self.get(token, &url, budget).await?;
            let rows = result.as_array().ok_or_else(|| msg::CF_LIST_FORMAT.to_string())?;
            if rows.is_empty() {
                // A claimed additional page must exist; do not call this a
                // complete catalog and silently lose Pages resources.
                return Err(msg::CF_PAGES_PAGINATION.into());
            }
            if output.len() + rows.len() > MAX_RESOURCES_PER_TYPE {
                return Err(msg::CF_PAGES_TOO_MANY.into());
            }
            output.extend(rows.iter().cloned());
        }
        Ok(output)
    }


    // Four in-flight reads per provider are enough to remove per-resource
    // serial latency without creating an unbounded Cloudflare request burst.
    // All calls still pass through the shared global ApiBudget.
    async fn worker_deployment(
        &self, token: &str, base: &str, row: Option<&(String, String, Value)>,
        budget: &ApiBudget,
    ) -> Option<Result<(Value, usize), String>> {
        let (name, _, _) = row?;
        Some(self.get(token,
            &format!("{base}/workers/scripts/{name}/deployments?page=1&per_page=1"),
            budget).await)
    }

    async fn pages_deployment(
        &self, token: &str, base: &str, project: Option<&Value>,
        budget: &ApiBudget,
    ) -> Option<Result<(Value, usize), String>> {
        let project = project?;
        let name = str_field(project, "name");
        if !valid_name(name) { return None; }
        Some(self.get(token,
            &format!("{base}/pages/projects/{name}/deployments?env=production"),
            budget).await)
    }

    #[cfg(test)]
    pub async fn discover(&self, account: &str, token: &str, budget: &ApiBudget) -> Result<Discovery, String> {
        self.discover_rotating(account, token, budget, &mut DetailCursor::default()).await
    }

    pub async fn discover_rotating(&self, account: &str, token: &str, budget: &ApiBudget,
        cursor: &mut DetailCursor,
    ) -> Result<Discovery, String> {
        let base = format!("/accounts/{account}");
        // The two catalog endpoints are independent: a failing Pages scope
        // must not conceal verified Workers, and vice versa.
        let pages_path = format!("{base}/pages/projects");
        let (workers, pages) = tokio::join!(
            self.list_workers(token, &base, budget),
            self.list_paginated(token, &pages_path, budget)
        );
        let workers_complete = workers.is_ok();
        let pages_complete = pages.is_ok();
        if !workers_complete && !pages_complete {
            return Err(msg::CF_DISCOVERY_UNAVAILABLE.into());
        }
        let mut complete = workers_complete && pages_complete;
        let mut warnings = Vec::<String>::new();
        if let Err(error) = &workers {
            warnings.push(format!("Workers: {error}"));
        }
        if let Err(error) = &pages {
            warnings.push(scoped_provider_warning("Pages", error, "Cloudflare Pages Read"));
        }
        let mut resources = Vec::new();
        let mut deferred = HashSet::new();
        let worker_count = workers.as_ref().map(|rows| rows.iter()
            .filter(|row| valid_name(str_field(row, "id"))).count()).unwrap_or(0);
        let page_count = pages.as_ref().map(|rows| rows.iter()
            .filter(|row| valid_name(str_field(row, "name"))).count()).unwrap_or(0);
        let reserved = crate::analytics::reserved_poll_calls(worker_count)
            + crate::security::RESERVED_POLL_CALLS;
        let (worker_count_selected, page_count_selected) =
            detail_counts(worker_count, page_count, budget.remaining().saturating_sub(reserved));

        if let Ok(workers) = workers {
            let mut script_list = Vec::new();
            for script in workers {
                let name = str_field(&script, "id");
                if !valid_name(name) { continue; }
                let tag = str_field(&script, "tag").to_owned();
                script_list.push((name.to_owned(), tag, script));
            }
            if worker_count_selected < script_list.len() {
                script_list.sort_by(|a, b| a.0.cmp(&b.0));
            }
            rotate_rows(&mut script_list, &mut cursor.workers, worker_count_selected);
            let (selected, waiting) = script_list.split_at(worker_count_selected);
            if !waiting.is_empty() {
                complete = false;
                for (name, _, _) in waiting {
                    let row = deferred_resource(account, name, "worker");
                    deferred.insert(row.key.clone());
                    resources.push(row);
                }
            }
            // Only selected deployments need their latest-build evidence.
            // Never interpolate unchecked provider values into the query.
            let tags: HashSet<String> = selected.iter().map(|(_, tag, _)| tag)
                .filter(|tag| tag.len() == 32 && tag.bytes().all(|ch| ch.is_ascii_hexdigit()))
                .cloned().collect();
            let mut tags = tags.into_iter().collect::<Vec<_>>();
            tags.sort();
            let mut latest = HashMap::<String, Value>::new();
            let mut checked_tags = HashSet::<String>::new();
            for chunk in tags.chunks(20) {
                let path = format!(
                    "{base}/builds/builds/latest?external_script_ids={}",
                    chunk.join(",")
                );
                match self.get(token, &path, budget).await {
                    Ok((result, _)) => {
                        if let Some(map) = result.get("builds").and_then(Value::as_object) {
                            for (key, value) in map {
                                latest.insert(key.to_owned(), value.clone());
                            }
                            checked_tags.extend(chunk.iter().cloned());
                        } else {
                            complete = false;
                            if !warnings.iter().any(|w| w.starts_with("Workers Builds:")) {
                                warnings.push("Workers Builds: invalid Cloudflare response".into());
                            }
                        }
                    }
                    Err(error) => {
                        complete = false;
                        if !warnings.iter().any(|w| w.starts_with("Workers Builds:")) {
                            warnings.push(scoped_provider_warning("Workers Builds", &error, "Workers CI Read"));
                        }
                    }
                }
            }
            for group in selected.chunks(4) {
                let (a,b,c,d) = tokio::join!(
                    self.worker_deployment(token, &base, group.first(), budget),
                    self.worker_deployment(token, &base, group.get(1), budget),
                    self.worker_deployment(token, &base, group.get(2), budget),
                    self.worker_deployment(token, &base, group.get(3), budget)
                );
                for ((name, tag, _), active_result) in group.iter()
                    .zip([a,b,c,d].into_iter().flatten()) {
                    let latest_build = latest.get(tag).or_else(|| latest.get(name));
                    let build = production_worker_build(latest_build);
                    // The batched latest-build endpoint includes previews.
                    // Excluding a preview is NOT evidence that no newer
                    // production attempt exists. Keep that status unverified.
                    let preview_excluded = latest_build.is_some() && build.is_none();
                    let active = active_result.as_ref().ok()
                        .and_then(|(result, _)| result.get("deployments"))
                        .and_then(Value::as_array);
                    let deployment_known = active_result.is_ok() && active.is_some();
                    let builds_known = checked_tags.contains(tag) && !preview_excluded;
                    if preview_excluded && !warnings.iter().any(|w| w.starts_with("Workers Builds:")) {
                        warnings.push("Workers Builds: production attempt unavailable after preview".into());
                    }
                    if !deployment_known || !builds_known {
                        complete = false;
                        if !deployment_known && !warnings.iter().any(|w| w.starts_with("Worker deployments:")) {
                            let reason = active_result.as_ref().err().map(String::as_str)
                                .unwrap_or("unexpected Cloudflare response");
                            warnings.push(format!("Worker deployments: {reason}"));
                        }
                    }
                    let choice = if !deployment_known {
                        select_worker_attempt(None, None, false)
                    } else {
                        select_worker_attempt(build, active.and_then(|rows| rows.first()), builds_known)
                    };
                    let mut url = format!("https://dash.cloudflare.com/{account}/workers/services/view/{name}/production");
                    if choice.detail == msg::DETAIL_WORKERS_BUILD && valid_uuid(&choice.attempt_id) {
                        url.push_str(&format!("/builds/{}", choice.attempt_id));
                    }
                    resources.push(Resource {
                        key: format!("worker:{name}"),
                        name: name.clone(),
                        kind: "worker".into(),
                        status: choice.status.into(),
                        changed_at: choice.changed_at,
                        attempt_id: choice.attempt_id,
                        url,
                        detail: choice.detail.into(),
                    });
                }
            }
        }

        if let Ok(mut projects) = pages {
            projects.retain(|project| valid_name(str_field(project, "name")));
            if page_count_selected < projects.len() {
                projects.sort_by(|a,b| str_field(a, "name").cmp(str_field(b, "name")));
            }
            rotate_rows(&mut projects, &mut cursor.pages, page_count_selected);
            let (selected, waiting) = projects.split_at(page_count_selected);
            if !waiting.is_empty() {
                complete = false;
                for project in waiting {
                    let row = deferred_resource(account, str_field(project, "name"), "pages");
                    deferred.insert(row.key.clone());
                    resources.push(row);
                }
            }
            for group in selected.chunks(4) {
                let (a,b,c,d) = tokio::join!(
                    self.pages_deployment(token, &base, group.first(), budget),
                    self.pages_deployment(token, &base, group.get(1), budget),
                    self.pages_deployment(token, &base, group.get(2), budget),
                    self.pages_deployment(token, &base, group.get(3), budget)
                );
                for (project, result) in group.iter().zip([a,b,c,d].into_iter()) {
                    let name = str_field(project, "name");
                    if !valid_name(name) { continue; }
                    let name = name.to_owned();
                    let Some(result) = result else { continue; };
                // Own the strings before the REST result is dropped. Holding
                // &str into a JSON Value from this match caused Rust E0597.
                let (state, attempt, timestamp, detail) = match result {
                    Ok((result, _)) => {
                        if let Some(deployment) = latest_pages_deployment(&result) {
                            (
                                pages_state(deployment).to_owned(),
                                str_field(deployment, "id").to_owned(),
                                pages_event_time(deployment).to_owned(),
                                msg::DETAIL_PAGES_DEPLOYMENT.to_owned(),
                            )
                        } else if result.as_array().is_some() {
                            ("unknown".into(), String::new(), String::new(), msg::DETAIL_NO_PAGES_DEPLOYMENTS.into())
                        } else {
                            complete = false;
                            ("unknown".into(), String::new(), String::new(), msg::DETAIL_PAGES_MALFORMED.into())
                        }
                    }
                    Err(error) => {
                        complete = false;
                        if !warnings.iter().any(|w| w.starts_with("Pages deployments:")) {
                            warnings.push(scoped_provider_warning("Pages deployments", &error, "Cloudflare Pages Read"));
                        }
                        ("unknown".into(), String::new(), String::new(), msg::DETAIL_PAGES_UNAVAILABLE.into())
                    },
                };
                    let mut url = format!("https://dash.cloudflare.com/{account}/pages/view/{name}");
                    if valid_uuid(&attempt) { url.push_str(&format!("/{attempt}")); }
                    resources.push(Resource {
                        key: format!("pages:{name}"),
                        name: name.clone(),
                        kind: "pages".into(),
                        status: state,
                        changed_at: timestamp,
                        attempt_id: attempt,
                        url,
                        detail,
                    });
                }
            }
        }
        resources.sort_by(|a, b| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase())
            .then_with(|| a.kind.cmp(&b.kind)));
        Ok(Discovery { resources, complete, workers_complete, pages_complete, warnings, deferred })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn mode_b_provider_errors_never_confuse_bad_requests_with_scopes_or_leak_text() {
        let unsafe_error = br#"{"errors":[{"message":"private URL and account information","code":1015}]}"#;
        assert_eq!(cloudflare_failure(reqwest::StatusCode::TOO_MANY_REQUESTS, unsafe_error),
            "Cloudflare HTTP 429 (code 1015)");
        assert_eq!(cloudflare_failure(reqwest::StatusCode::BAD_REQUEST,
            br#"{"errors":[{"code":"8000024","message":"secret"}]}"#), "Cloudflare HTTP 400");
        assert_eq!(scoped_provider_warning("Pages", "Cloudflare HTTP 400 (code 8000024)",
            "Cloudflare Pages Read"), "Pages: Cloudflare HTTP 400 (code 8000024)");
        assert_eq!(scoped_provider_warning("Pages", "Cloudflare HTTP 429 (code 1015)",
            "Cloudflare Pages Read"), "Pages: Cloudflare HTTP 429 (code 1015)");
        assert_eq!(scoped_provider_warning("Workers Builds", "Cloudflare HTTP 403",
            "Workers CI Read"), "Workers Builds: Cloudflare HTTP 403 (check Workers CI Read)");
    }

    #[test]
    fn mode_b_latest_attempts_use_absolute_times_and_uncertainty_not_response_order() {
        let unordered = json!([
            {"id":"later-clock-earlier-utc","created_on":"2026-10-26T12:30:00+03:00"},
            {"id":"earlier-clock-later-utc","created_on":"2026-10-26T10:00:00Z"},
            {"id":"invalid","created_on":"not-an-instant"}
        ]);
        let chosen = latest_pages_deployment(&unordered).unwrap();
        assert_eq!(str_field(chosen, "id"), "earlier-clock-later-utc");
        let latest_build = json!({"build_uuid":"a", "created_on":"2026-10-26T10:01:00Z",
            "status":"queued", "build_outcome":"fail"});
        let old_live = json!({"id":"b", "created_on":"2026-10-26T10:00:00Z"});
        assert_eq!(select_worker_attempt(Some(&latest_build), Some(&old_live), true).status,
            "deploying");
        assert_eq!(select_worker_attempt(Some(&latest_build), Some(&old_live), false).status,
            "unknown");
        assert_eq!(select_worker_attempt(None, Some(&old_live), false).status,
            "unknown");
    }

    #[test]
    fn cloudflare_error_messages_expose_only_numeric_codes_not_private_details() {
        let body = br#"{"errors":[{"code":7001,"message":"account 123: secret detail"}]}"#;
        assert_eq!(
            cloudflare_failure(reqwest::StatusCode::BAD_REQUEST, body),
            "Cloudflare HTTP 400 (code 7001)"
        );
        assert_eq!(
            cloudflare_failure(reqwest::StatusCode::FORBIDDEN, b"not json"),
            "Cloudflare HTTP 403"
        );
    }

    #[test]
    fn pages_initial_request_has_no_list_options_and_followup_uses_page_only() {
        assert_eq!(
            pages_page_path("/accounts/abc/pages/projects", 1),
            "/accounts/abc/pages/projects"
        );
        assert_eq!(
            pages_page_path("/accounts/abc/pages/projects", 2),
            "/accounts/abc/pages/projects?page=2"
        );
        assert_eq!(
            pages_page_path("/accounts/abc/pages/projects?order=name", 3),
            "/accounts/abc/pages/projects?order=name&page=3"
        );
        assert!(!pages_page_path("/accounts/abc/pages/projects", 1).contains('?'));
        assert_eq!(
            scoped_provider_warning("Pages", "Cloudflare HTTP 400", "Cloudflare Pages Read"),
            "Pages: Cloudflare HTTP 400"
        );
        assert_eq!(
            scoped_provider_warning("Pages", "Cloudflare HTTP 403", "Cloudflare Pages Read"),
            "Pages: Cloudflare HTTP 403 (check Cloudflare Pages Read)"
        );
    }

    #[test]
    fn pages_latest_deployment_uses_timestamps_not_provider_array_order() {
        let unordered = json!([
            {"id":"old", "created_on":"2026-10-24T15:00:00Z"},
            {"id":"new", "created_on":"2026-10-25T09:00:00Z"},
            {"id":"middle", "created_on":"2026-10-24T23:00:00Z"}
        ]);
        assert_eq!(str_field(latest_pages_deployment(&unordered).unwrap(), "id"), "new");
        assert!(latest_pages_deployment(&json!([])).is_none());
        assert!(latest_pages_deployment(&json!({"result":[]})).is_none());
    }

    #[test]
    fn pages_production_and_worker_pull_request_previews_stay_separate() {
        let deployments = json!([
            {"environment":"production","id":"live","created_on":"2026-10-26T12:00:00Z",
             "latest_stage":{"status":"success"}},
            {"environment":"preview","id":"preview","created_on":"2026-10-27T12:00:00Z",
             "latest_stage":{"status":"failure"}}
        ]);
        assert_eq!(str_field(latest_pages_deployment(&deployments).unwrap(),"id"),"live");
        assert!(latest_pages_deployment(&json!([{"environment":"preview",
            "created_on":"2026-10-27T12:00:00Z"}])).is_none());
        let pr = json!({"build_trigger_metadata":{"build_trigger_source":"pull_request"},
            "status":"stopped","build_outcome":"fail"});
        assert!(production_worker_build(Some(&pr)).is_none());
        let push = json!({"build_trigger_metadata":{"build_trigger_source":"push"},
            "status":"queued"});
        assert_eq!(worker_state(production_worker_build(Some(&push)).unwrap()),"deploying");
    }

    #[test]
    fn worker_list_contract_expects_array_without_silent_defaults() {
        let workers = json!([{"id":"a", "tag":"1234"}, {"id":"b"}]);
        assert_eq!(parse_worker_scripts(&workers).unwrap().len(), 2);
        assert!(parse_worker_scripts(&json!({"result":[]})).is_err());
        assert!(parse_worker_scripts(&Value::Null).is_err());
    }

    #[test]
    fn next_worker_attempt_overrides_previous_failure() {
        assert_eq!(worker_state(&json!({"status":"stopped","build_outcome":"fail"})), "failed");
        assert_eq!(worker_state(&json!({"status":"running","build_outcome":null})), "deploying");
        assert_eq!(worker_state(&json!({"status":"queued","build_outcome":"fail"})), "deploying");
    }

    #[test]
    fn worker_terminal_states_are_explicit() {
        assert_eq!(worker_state(&json!({"status":"stopped","build_outcome":"success"})), "healthy");
        assert_eq!(worker_state(&json!({"status":"stopped","build_outcome":"skipped"})), "unknown");
        assert_eq!(worker_state(&json!({"status":"stopped","build_outcome":"terminated"})), "failed");
        assert_eq!(worker_state(&json!({})), "unknown");
    }

    #[test]
    fn pages_latest_deployment_state_is_authoritative() {
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"active"}})), "deploying");
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"failure"}})), "failed");
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"success"}})), "healthy");
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"skipped"}})), "unknown");
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"canceled"}})), "unknown");
        assert_eq!(pages_state(&json!({"is_skipped":true,"latest_stage":{"status":"success"}})), "unknown");
        assert_eq!(pages_state(&json!({"is_skipped":false,"latest_stage":{"status":"success"}})), "healthy");
        assert_eq!(pages_state(&json!({"latest_stage":{"status":"active"}})), "deploying");
    }

    #[test]
    fn cloudflare_response_fixtures_prefer_newer_build_attempts() {
        // Shapes follow documented GET /builds/builds/latest and
        // GET /workers/scripts/{name}/deployments success responses.
        let tag = "dd7160bb9cef458093557736f4b9e75b";
        let response = json!({"success":true, "result":{"builds": {
            "dd7160bb9cef458093557736f4b9e75b": {"build_uuid":"182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26e",
                  "created_on":"2026-10-23T12:00:00Z", "status":"running"}
        }}});
        let build = &response["result"]["builds"][tag];
        let deployment = json!({"result":{"deployments":[{
            "id":"023e105f-2a42-4f8b-a1c1-73f6a2a30c0f",
            "created_on":"2026-10-23T11:59:00Z"
        }]}});
        let active = &deployment["result"]["deployments"][0];
        let chosen = select_worker_attempt(Some(build), Some(active), true);
        assert_eq!(chosen.status, "deploying");
        assert_eq!(chosen.detail, "Latest Cloudflare Workers build");
        assert_eq!(chosen.changed_at, "2026-10-23T12:00:00Z");

        let failed = json!({"created_on":"2026-10-23T12:00:00Z",
            "build_uuid":"182bd5e5-6e1a-4fe4-a799-aa6d9a6ab26e",
            "status":"stopped", "build_outcome":"fail"});
        assert_eq!(select_worker_attempt(Some(&failed), Some(active), true).status, "failed");
        let manual = json!({"id":"023e105f-2a42-4f8b-a1c1-73f6a2a30c0f",
            "created_on":"2026-10-23T12:01:00Z"});
        assert_eq!(select_worker_attempt(Some(&failed), Some(&manual), true).status, "healthy");
    }

    #[test]
    fn unavailable_build_information_cannot_be_inferred_as_healthy() {
        let active = json!({"id":"023e105f-2a42-4f8b-a1c1-73f6a2a30c0f",
            "created_on":"2026-10-23T12:01:00Z"});
        assert_eq!(select_worker_attempt(None, Some(&active), false).status, "unknown");
        assert_eq!(select_worker_attempt(None, Some(&active), true).status, "healthy");
        assert_eq!(select_worker_attempt(None, None, true).status, "unknown");
    }

    #[test]
    fn newer_active_deployment_can_resolve_an_older_failed_build() {
        let build = json!({"created_on":"2026-10-22T12:00:00Z", "status":"stopped", "build_outcome":"fail"});
        let newer = json!({"created_on":"2026-10-22T12:01:00Z"});
        let older = json!({"created_on":"2026-10-22T11:59:00Z"});
        assert!(deployed_after_build(&newer, &build));
        assert!(!deployed_after_build(&older, &build));
        assert!(!deployed_after_build(&json!({}), &build));
    }

    #[test]
    fn status_transition_time_is_not_build_creation_time() {
        let build = json!({
            "status": "stopped", "created_on":"2026-10-23T09:00:00Z",
            "running_on":"2026-10-23T09:01:00Z",
            "stopped_on":"2026-10-23T09:20:00Z"
        });
        assert_eq!(worker_event_time(&build), "2026-10-23T09:20:00Z");
        let running = json!({
            "status":"running", "created_on":"2026-10-23T09:00:00Z",
            "running_on":"2026-10-23T09:05:00Z"
        });
        assert_eq!(worker_event_time(&running), "2026-10-23T09:05:00Z");
        assert_eq!(worker_event_time(&json!({"status":"queued","created_on":"2026-10-23T09:00:00Z"})),
            "2026-10-23T09:00:00Z");
    }

    #[test]
    fn pages_stage_event_time_tracks_completion() {
        let done = json!({
            "created_on":"2026-10-23T09:00:00Z",
            "latest_stage":{"status":"failure","started_on":"2026-10-23T09:01:00Z","ended_on":"2026-10-23T09:03:00Z"}
        });
        assert_eq!(pages_event_time(&done), "2026-10-23T09:03:00Z");
        let active = json!({"latest_stage":{"status":"active","started_on":"2026-10-23T09:02:00Z"}});
        assert_eq!(pages_event_time(&active), "2026-10-23T09:02:00Z");
        let missing = json!({"created_on":"2026-10-23T09:00:00Z","latest_stage":{}});
        assert_eq!(pages_event_time(&missing), "2026-10-23T09:00:00Z");
    }

    #[test]
    fn accepts_only_real_uuid_shapes_for_deep_links() {
        assert!(valid_uuid("d1a48d17-1547-4097-9ac4-26f092366eb4"));
        assert!(!valid_uuid("unknown"));
        assert!(!valid_uuid("a1234567-aaaa-bbbb-cccc-dddddddddddd/redirect"));
        assert!(!valid_uuid(""));
    }

    #[test]
    fn reject_untrusted_names_in_generated_dashboard_links() {
        assert!(valid_name("growth-api"));
        assert!(valid_name("personal_landing"));
        assert!(!valid_name("../redirect?token=x"));
        assert!(!valid_name("name/other"));
        assert!(!valid_name(""));
    }
}

#[cfg(test)]
#[path = "cloudflare_http_tests.rs"]
mod http_tests;
