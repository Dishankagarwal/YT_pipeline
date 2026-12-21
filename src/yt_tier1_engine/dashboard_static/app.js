"use strict";

const state = { videos: [], selectedId: null, filter: "", toastTimer: null };
const $ = (selector) => document.querySelector(selector);

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = String(text);
  return element;
}

function safeLink(url, label) {
  const anchor = node("a", "", label || url);
  try {
    const parsed = new URL(url, window.location.origin);
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      anchor.href = parsed.href;
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    } else {
      anchor.removeAttribute("href");
    }
  } catch {
    anchor.removeAttribute("href");
  }
  return anchor;
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.toggle("error", isError);
  toast.classList.add("visible");
  window.clearTimeout(state.toastTimer);
  state.toastTimer = window.setTimeout(() => toast.classList.remove("visible"), 4200);
}

async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.method === "POST") {
    headers.set("Content-Type", "application/json");
    headers.set("X-Requested-With", "YT-Tier1-Dashboard");
  }
  const response = await fetch(path, { ...options, headers, cache: "no-store" });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

function statusClass(status) {
  return `status-chip status-${String(status).toLowerCase()}`;
}

function renderQueue() {
  const list = $("#queue-list");
  list.replaceChildren();
  const visible = state.videos.filter((video) => !state.filter || video.status === state.filter);
  if (!visible.length) {
    list.append(node("p", "empty-note", state.videos.length ? "No videos match this filter." : "Your queue is empty. Add a topic or discover new ones."));
    return;
  }
  visible.forEach((video) => {
    const button = node("button", `queue-item${state.selectedId === video.video_id ? " selected" : ""}`);
    button.type = "button";
    button.setAttribute("aria-label", `Open ${video.topic_title}, ${video.status}`);
    button.addEventListener("click", () => selectVideo(video.video_id));
    button.append(node("span", "queue-title", video.topic_title));
    const meta = node("span", "queue-meta");
    meta.append(
      node("span", "queue-source", `${video.source_type} · ${hostname(video.source_url)}`),
      node("span", statusClass(video.status), video.status.replaceAll("_", " ")),
    );
    button.append(meta);
    const foot = node("span", "queue-foot");
    foot.append(node("span", "horizon-chip", video.content_horizon));
    if (video.relevance_score !== null && video.relevance_score !== undefined) {
      foot.append(node("span", "score-chip", `T1 ${video.relevance_score}/10`));
    }
    button.append(foot);
    list.append(button);
  });
}

function hostname(value) {
  try { return new URL(value).hostname; } catch { return value; }
}

function renderJobs(jobs) {
  const list = $("#jobs-list");
  list.replaceChildren();
  const active = jobs.filter((job) => job.status === "queued" || job.status === "running").length;
  $("#active-job-count").textContent = `${active} active`;
  if (!jobs.length) {
    list.append(node("p", "empty-note", "No tasks yet."));
    return;
  }
  jobs.slice(0, 8).forEach((job) => {
    const row = node("article", "job-row");
    const top = node("div", "job-top");
    top.append(
      node("span", "job-name", `${job.operation}${job.video_id ? ` · video #${job.video_id}` : ""}`),
      node("span", `job-status ${job.status}`, job.status),
    );
    row.append(top, node("p", "job-time", new Date(job.created_at).toLocaleString()));
    if (job.error) row.append(node("p", "job-message", job.error));
    if (job.result && job.result.queued_count !== undefined) {
      row.append(node("p", "job-message", `${job.result.queued_count} new topic(s) queued.`));
    } else if (job.result && job.result.path) {
      row.append(node("p", "job-message", `Saved: ${job.result.path}`));
    }
    list.append(row);
  });
}

function updateCredentials(credentials) {
  [
    ["gemini", "credential-gemini"],
    ["youtube", "credential-youtube"],
    ["sec_user_agent", "credential-sec"],
    ["elevenlabs", "credential-elevenlabs"],
    ["cartesia", "credential-cartesia"],
    ["pexels", "credential-pexels"],
    ["pixabay", "credential-pixabay"],
  ].forEach(([key, id]) => {
    const element = document.getElementById(id);
    const ready = Boolean(credentials[key]);
    element.textContent = ready
      ? "Connected"
      : key === "gemini"
        ? "Needed for research"
        : "Optional";
    element.classList.toggle("ready", ready);
    element.classList.toggle("missing", !ready && key === "gemini");
  });
  const providerNames = {
    mock: "Silent test audio",
    kokoro: "Kokoro · local voice",
    elevenlabs: "ElevenLabs",
    cartesia: "Cartesia",
  };
  $("#credential-provider").textContent =
    providerNames[credentials.tts_provider] || credentials.tts_provider || "Not selected";
  $("#credential-provider").classList.add("ready");
}

async function loadOverview() {
  try {
    const data = await request("/api/overview");
    state.videos = data.videos;
    $("#metric-total").textContent = data.total;
    $("#metric-discovered").textContent = data.counts.DISCOVERED || 0;
    $("#metric-researched").textContent = data.counts.RESEARCHED || 0;
    $("#metric-review").textContent = (data.counts.NEEDS_REVIEW || 0) + (data.counts.FAILED || 0);
    $("#queue-count").textContent = data.total;
    $("#updated-at").replaceChildren(
      node("span", "status-dot"),
      document.createTextNode(`Updated ${new Date().toLocaleTimeString()}`),
    );
    updateCredentials(data.credentials);
    renderJobs(data.jobs);
    renderQueue();
    if (state.selectedId && state.videos.some((video) => video.video_id === state.selectedId)) {
      await loadDetail(state.selectedId);
    } else if (state.selectedId) {
      state.selectedId = null;
      renderDetailEmpty();
    }
  } catch (error) {
    $("#updated-at").textContent = "Could not reach local dashboard";
    showToast(error.message, true);
  }
}

function renderDetailEmpty() {
  const panel = $("#detail-panel");
  panel.replaceChildren();
  const empty = node("div", "detail-empty");
  empty.append(
    node("div", "empty-icon", "↗"),
    node("h2", "", "Select a video"),
    node("p", "", "Choose an item from the queue to review its sources, research dossier, script, and next actions."),
  );
  panel.append(empty);
}

function renderDetail(data) {
  const panel = $("#detail-panel");
  panel.replaceChildren();
  const content = node("div", "detail-content");
  const header = node("div", "detail-heading");
  const titleBlock = node("div");
  titleBlock.append(node("p", "eyebrow", `VIDEO #${data.video_id}`), node("h2", "", data.topic_title));
  titleBlock.append(safeLink(data.source_url, data.source_url));
  const meta = node("div", "detail-meta");
  meta.append(node("span", statusClass(data.status), data.status.replaceAll("_", " ")));
  meta.append(node("span", "horizon-chip", data.content_horizon));
  if (data.relevance_score !== null && data.relevance_score !== undefined) {
    meta.append(node("span", "score-chip", `Tier-1 ${data.relevance_score}/10`));
  }
  if (data.tts_char_count) {
    meta.append(node("span", "horizon-chip", `${data.tts_char_count} TTS chars`));
  }
  titleBlock.append(meta);
  header.append(titleBlock);
  content.append(header);
  const hasUncorroboratedEvidence = dossierHasUncorroboratedEvidence(data.dossier);
  if (data.status === "RESEARCHED" && hasUncorroboratedEvidence) {
    content.append(node(
      "p",
      "review-banner",
      "Single-source evidence is present. Draft generation can use it, but Gate 1 will require fact-checking before approval.",
    ));
  }
  if (data.status === "PACKAGED") {
    const warning = data.script?.fact_check_required
      ? "Gate 1 fact-check required: verify uncorroborated claims and chart data before approving."
      : "Human review required: check factual claims, citations, narration, and visual direction before approving.";
    content.append(node("p", "review-banner", warning));
  }
  const actions = node("div", "detail-actions");
  if (data.status === "DISCOVERED") {
    actions.append(actionButton("Research this topic", "research", data.video_id, "button-primary"));
  }
  if (data.status === "RESEARCHED") {
    const label = hasUncorroboratedEvidence
      ? "Draft with uncorroborated facts"
      : "Generate script package";
    actions.append(actionButton(label, "draft", data.video_id, "button-primary"));
  }
  if (data.status === "PACKAGED") {
    actions.append(actionButton("Approve script", "approve-script", data.video_id, "button-warning"));
  }
  content.append(actions);
  if (data.dossier) renderDossier(content, data.dossier);
  if (data.script) renderScript(content, data.script);
  if (Array.isArray(data.asset_licenses) && data.asset_licenses.length) {
    renderAssetLicenses(content, data.asset_licenses);
  }
  if (!data.dossier && !data.script) {
    const section = node("section", "detail-section");
    section.append(node("h3", "", "No research or script package yet"));
    section.append(node("p", "", "Run the next workflow action when ready. Live Gemini actions require configured credentials and available API quota."));
    content.append(section);
  }
  panel.append(content);
}

function dossierHasUncorroboratedEvidence(dossier) {
  if (!dossier) return false;
  const evidence = [
    ...(dossier.claims || []),
    ...(dossier.timeline || []),
    ...(dossier.counter_arguments || []),
    ...(dossier.chart_datasets || []).flatMap((dataset) => dataset.points || []),
  ];
  return evidence.some((item) => item?.corroborated === false);
}

function actionButton(label, action, videoId, className) {
  const button = node("button", `button ${className}`, label);
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const response = await request(`/api/videos/${videoId}/${action}`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (response.job) {
        showToast(`${action === "draft" ? "Script generation" : "Research"} queued.`);
      } else {
        showToast("Script approved. Rendering has not started.");
      }
      await loadOverview();
      await loadDetail(videoId);
    } catch (error) {
      showToast(error.message, true);
      button.disabled = false;
    }
  });
  return button;
}

function section(title) {
  const element = node("section", "detail-section");
  element.append(node("h3", "", title));
  return element;
}

function renderDossier(content, dossier) {
  const research = section("Research dossier");
  research.append(node("p", "", dossier.core_thesis || "No core thesis recorded."));
  if (Array.isArray(dossier.claims) && dossier.claims.length) {
    research.append(node("h4", "subsection-title", `Evidence claims · ${dossier.claims.length}`));
    dossier.claims.forEach((claim) => research.append(renderClaim(claim)));
  }
  if (Array.isArray(dossier.timeline) && dossier.timeline.length) {
    research.append(node("h4", "subsection-title", `Timeline · ${dossier.timeline.length}`));
    dossier.timeline.forEach((claim) => {
      const card = renderClaim(claim);
      if (claim.date) card.prepend(node("div", "scene-header", claim.date));
      research.append(card);
    });
  }
  if (Array.isArray(dossier.counter_arguments) && dossier.counter_arguments.length) {
    research.append(node("h4", "subsection-title", "Counter-arguments"));
    dossier.counter_arguments.forEach((claim) => research.append(renderClaim(claim)));
  }
  if (Array.isArray(dossier.chart_datasets) && dossier.chart_datasets.length) {
    research.append(node("h4", "subsection-title", "Sourced datasets"));
    dossier.chart_datasets.forEach((dataset) => {
      const card = node("article", "claim-card");
      card.append(node("p", "claim-text", `${dataset.title} · ${dataset.chart_type} · ${dataset.unit}`));
      (dataset.points || []).forEach((point) => card.append(renderClaim(point)));
      research.append(card);
    });
  }
  if (Array.isArray(dossier.source_urls) && dossier.source_urls.length) {
    research.append(node("h4", "subsection-title", "Grounding sources"));
    dossier.source_urls.forEach((url) => {
      const line = node("p");
      line.append(safeLink(url));
      research.append(line);
    });
  }
  content.append(research);
}

function renderClaim(claim) {
  const card = node("article", "claim-card");
  card.append(node("p", "claim-text", claim.claim || `${claim.label || "Data point"}: ${claim.value ?? ""} ${claim.unit || ""}`));
  const badges = node("div", "claim-meta");
  badges.append(node("span", claim.corroborated ? "status-chip status-researched" : "status-chip status-needs_review", claim.corroborated ? "CORROBORATED" : "NOT CORROBORATED"));
  if (claim.date) badges.append(node("span", "horizon-chip", claim.date));
  if (claim.label) badges.append(node("span", "horizon-chip", `${claim.label}: ${claim.value} ${claim.unit || ""}`));
  card.append(badges);
  if (claim.source_url) card.append(safeLink(claim.source_url, "Primary source"));
  (claim.supporting_source_urls || []).forEach((url) => {
    const wrapper = node("span");
    wrapper.append(document.createTextNode(" · "), safeLink(url, "Supporting source"));
    card.append(wrapper);
  });
  if (claim.uncertainty_flag) card.append(node("p", "uncertainty", `Uncertainty: ${claim.uncertainty_flag}`));
  return card;
}

function renderScript(content, script) {
  const packageSection = section("Script package");
  packageSection.append(node("p", "", `Selected title: ${script.selected_title || "—"} · ${script.narration_word_count || 0} narration words · ${script.format_style || "format not set"}`));
  if (script.hook_30s_text) {
    packageSection.append(node("h4", "subsection-title", "Opening hook"));
    packageSection.append(node("p", "", script.hook_30s_text));
  }
  if (Array.isArray(script.title_variants)) {
    packageSection.append(node("h4", "subsection-title", "Title options"));
    script.title_variants.forEach((title) => packageSection.append(node("p", "claim-text", title)));
  }
  if (Array.isArray(script.thumbnail_concepts)) {
    packageSection.append(node("h4", "subsection-title", "Thumbnail concepts"));
    script.thumbnail_concepts.forEach((concept) => {
      const card = node("article", "concept-card");
      card.append(node("p", "claim-text", concept.visual_concept || ""));
      card.append(node("p", "scene-visual", concept.text_overlay || ""));
      if (concept.fact_ref) card.append(node("span", "mono", `Fact: ${concept.fact_ref}`));
      packageSection.append(card);
    });
  }
  if (script.description) {
    packageSection.append(node("h4", "subsection-title", "Description"));
    packageSection.append(node("p", "", script.description));
  }
  if (Array.isArray(script.review_flags) && script.review_flags.length) {
    packageSection.append(node("h4", "subsection-title", "Review flags"));
    script.review_flags.forEach((flag) => packageSection.append(node("p", "review-banner", flag)));
  }
  if (Array.isArray(script.scenes)) {
    packageSection.append(node("h4", "subsection-title", `Scenes · ${script.scenes.length}`));
    script.scenes.forEach((scene) => {
      const card = node("article", "scene-card");
      const top = node("div", "scene-header");
      top.append(node("span", "", `SCENE ${scene.scene_id}`), node("span", "", scene.visual_type));
      card.append(top);
      card.append(node("p", "scene-text", scene.narration));
      card.append(node("p", "scene-visual", `Visual direction: ${scene.visual_brief}`));
      if (scene.claim_refs?.length) card.append(node("p", "scene-visual", `Claim references: ${scene.claim_refs.join(", ")}`));
      const sources = node("div", "scene-sources");
      (scene.source_urls || []).forEach((url) => sources.append(safeLink(url, hostname(url))));
      card.append(sources);
      packageSection.append(card);
    });
  }
  if (script.human_review_required) {
    packageSection.append(node("p", "review-banner", "This package is a draft. Human approval is required; approving here does not start rendering or publishing."));
  }
  content.append(packageSection);
}

function renderAssetLicenses(content, licenses) {
  const sectionElement = section(`Stock asset licenses · ${licenses.length}`);
  licenses.forEach((license) => {
    const card = node("article", "claim-card");
    card.append(node("p", "claim-text", `${license.attribution} · ${license.license_name}`));
    const detail = node("div", "claim-meta");
    detail.append(node(
      "span",
      license.commercial_ok ? "status-chip status-researched" : "status-chip status-needs_review",
      license.commercial_ok ? "PLATFORM LICENSE: COMMERCIAL" : "COMMERCIAL USE NOT CLEARED",
    ));
    card.append(detail);
    card.append(safeLink(license.source_url, "Asset source"));
    card.append(document.createTextNode(" · "));
    card.append(safeLink(license.license_url, "License terms"));
    if (license.rights_note) card.append(node("p", "uncertainty", license.rights_note));
    sectionElement.append(card);
  });
  content.append(sectionElement);
}

async function loadDetail(videoId) {
  try {
    const data = await request(`/api/videos/${videoId}`);
    renderDetail(data);
  } catch (error) {
    showToast(error.message, true);
  }
}

async function selectVideo(videoId) {
  state.selectedId = videoId;
  renderQueue();
  await loadDetail(videoId);
}

$("#refresh-button").addEventListener("click", loadOverview);
$("#status-filter").addEventListener("change", (event) => {
  state.filter = event.target.value;
  renderQueue();
});

$("#ingest-button").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await request("/api/actions/ingest", {
      method: "POST",
      body: JSON.stringify({ limit: Number($("#ingest-limit").value) }),
    });
    showToast("Topic discovery queued. You can continue reviewing the queue.");
    await loadOverview();
  } catch (error) {
    showToast(error.message, true);
  } finally {
    button.disabled = false;
  }
});

$("#topic-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector('button[type="submit"]');
  const formData = new FormData(form);
  submit.disabled = true;
  try {
    const result = await request("/api/topics", {
      method: "POST",
      body: JSON.stringify({
        title: formData.get("title"),
        url: formData.get("url"),
        summary: formData.get("summary"),
        content_horizon: formData.get("content_horizon"),
      }),
    });
    form.reset();
    showToast(`Topic added as video #${result.video_id}.`);
    await loadOverview();
    await selectVideo(result.video_id);
  } catch (error) {
    showToast(error.message, true);
  } finally {
    submit.disabled = false;
  }
});

loadOverview();
window.setInterval(loadOverview, 4000);
