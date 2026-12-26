"use strict";

const STEP_CONTENT = {
  discover: {
    eyebrow: "STEP 1 · DISCOVER",
    title: "Find your next story.",
    subtitle: "Explore technology stories or add one you already have in mind.",
    queueEyebrow: "FRESH IDEAS",
    queueTitle: "Stories to explore",
    queueGuide: "Choose an idea, then continue to Research.",
    statuses: ["DISCOVERED"],
    empty: "No new ideas yet. Discover topics or add a story to begin.",
  },
  research: {
    eyebrow: "STEP 2 · RESEARCH",
    title: "Build the evidence.",
    subtitle: "Research one story, then review its claims, sources, and uncertainty.",
    queueEyebrow: "RESEARCH WORKSPACE",
    queueTitle: "Stories to research",
    queueGuide: "Select a discovered story to research or a dossier to review.",
    statuses: ["DISCOVERED", "RESEARCHED"],
    empty: "No stories are ready for research yet. Start in Discover.",
  },
  script: {
    eyebrow: "STEP 3 · SCRIPT",
    title: "Draft and review the script.",
    subtitle: "Turn reviewed research into a script, then approve it before production.",
    queueEyebrow: "SCRIPT WORKSPACE",
    queueTitle: "Research-ready stories",
    queueGuide: "Select research to draft, or a packaged script to review and approve.",
    statuses: ["RESEARCHED", "PACKAGED"],
    empty: "No researched stories yet. Complete the Research step first.",
  },
  video: {
    eyebrow: "STEP 4 · VIDEO",
    title: "Build and watch your video.",
    subtitle: "Rendering is available only after you approve the script.",
    queueEyebrow: "VIDEO WORKSPACE",
    queueTitle: "Video pipeline",
    queueGuide: "Select a packaged script to approve, or an approved video to build or preview.",
    statuses: ["PACKAGED", "SCRIPT_APPROVED", "RENDERED", "QA_APPROVED", "UPLOADED", "ANALYZED"],
    empty: "No video is ready yet. Approve a script in the Script step first.",
  },
};

const state = {
  videos: [],
  counts: {},
  selectedId: null,
  activeStep: "discover",
  detailSignature: null,
  toastTimer: null,
};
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
  const step = STEP_CONTENT[state.activeStep];
  const visible = state.videos.filter((video) => step.statuses.includes(video.status));
  $("#queue-count").textContent = visible.length;
  $("#queue-stage-count").textContent = `${visible.length} ${visible.length === 1 ? "story" : "stories"}`;
  if (!visible.length) {
    list.append(node("p", "empty-note", step.empty));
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

function renderStepNavigation() {
  const counts = state.counts;
  const stepCounts = {
    discover: counts.DISCOVERED || 0,
    research: (counts.DISCOVERED || 0) + (counts.RESEARCHED || 0),
    script: (counts.RESEARCHED || 0) + (counts.PACKAGED || 0),
    video:
      (counts.PACKAGED || 0) +
      (counts.SCRIPT_APPROVED || 0) +
      (counts.RENDERED || 0) +
      (counts.QA_APPROVED || 0) +
      (counts.UPLOADED || 0) +
      (counts.ANALYZED || 0),
  };
  document.querySelectorAll(".step-tab").forEach((tab) => {
    const active = tab.dataset.step === state.activeStep;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
    $("#step-count-" + tab.dataset.step).textContent = stepCounts[tab.dataset.step] || 0;
  });
  const content = STEP_CONTENT[state.activeStep];
  $("#page-eyebrow").textContent = content.eyebrow;
  $("#page-title").textContent = content.title;
  $("#page-subheading").textContent = content.subtitle;
  $("#queue-eyebrow").textContent = content.queueEyebrow;
  $("#queue-title").firstChild.textContent = content.queueTitle + " ";
  $("#queue-guide").replaceChildren(node("span", "guide-dot"), document.createTextNode(content.queueGuide));
  $("#hero-banner").hidden = state.activeStep !== "discover";
  $("#metrics").hidden = state.activeStep !== "discover";
  $("#add-panel").hidden = state.activeStep !== "discover";
  $("#step-content").setAttribute("aria-labelledby", `step-${state.activeStep}`);
  renderQueue();
}

async function setActiveStep(step) {
  if (!STEP_CONTENT[step]) return;
  state.activeStep = step;
  renderStepNavigation();
  const visible = state.videos.filter((video) => STEP_CONTENT[step].statuses.includes(video.status));
  if (!visible.some((video) => video.video_id === state.selectedId)) {
    state.selectedId = visible[0]?.video_id ?? null;
  }
  renderQueue();
  if (state.selectedId !== null) await loadDetail(state.selectedId);
  else renderDetailEmpty();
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
    if (job.status === "queued" || job.status === "running") {
      const progressBlock = node("div", "job-progress-block");
      const progressLine = node("div", "job-progress-line");
      const activityLabels = {
        ingest: "Collecting and scoring topics",
        research: "Researching and validating sources",
        draft: "Generating script with Gemini",
      };
      progressLine.append(node(
        "span",
        "job-progress-message",
        job.progress_message || (activityLabels[job.operation] ?? "Working"),
      ));
      if (Number.isFinite(job.progress)) {
        progressLine.append(node("span", "job-progress-percent", `${job.progress}%`));
      }
      const progressBar = node("progress", "job-progress");
      progressBar.max = 100;
      progressBar.setAttribute("aria-label", `${job.operation} progress`);
      if (Number.isFinite(job.progress)) progressBar.value = job.progress;
      else progressBar.removeAttribute("value");
      progressBlock.append(progressLine, progressBar);
      row.append(progressBlock);
    } else if (job.status === "failed" && job.progress_message) {
      row.append(node("p", "job-progress-message job-stopped", job.progress_message));
    }
    if (job.error) row.append(node("p", "job-message", job.error));
    if (job.result && job.result.queued_count !== undefined) {
      row.append(node("p", "job-message", `${job.result.queued_count} new topic(s) queued.`));
    } else if (job.result && job.result.path) {
      row.append(node("p", "job-message", `Saved: ${job.result.path}`));
    }
    if (job.status === "succeeded" && ["prepare", "draft"].includes(job.operation) &&
        state.videos.some(video => video.video_id === job.video_id && video.status === "PACKAGED")) {
      const open = node("button", "button button-secondary", "Review script");
      open.type = "button";
      open.onclick = () => {
        state.selectedId = job.video_id;
        setActiveStep("script");
      };
      row.append(open);
    }
    if (job.status === "failed" && job.retryable) {
      const actions = node("div", "job-actions");
      const retryButton = node("button", "button button-secondary retry-button", "Retry task");
      retryButton.type = "button";
      retryButton.addEventListener("click", () => retryJob(job, retryButton));
      actions.append(retryButton);
      row.append(actions);
    }
    list.append(row);
  });
}

async function retryJob(job, button) {
  button.disabled = true;
  button.textContent = "Retrying…";
  try {
    const response = await request(`/api/jobs/${encodeURIComponent(job.job_id)}/retry`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    showToast(`${response.job.operation} retry queued.`);
    await loadOverview();
  } catch (error) {
    button.disabled = false;
    button.textContent = "Retry task";
    showToast(error.message, true);
  }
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
  const configuredCount = [
    "gemini",
    "youtube",
    "sec_user_agent",
    "elevenlabs",
    "cartesia",
    "pexels",
    "pixabay",
  ].filter((key) => Boolean(credentials[key])).length;
  $("#connection-count").textContent = `${configuredCount} ready`;
}

async function loadOverview() {
  try {
    const data = await request("/api/overview");
    state.videos = data.videos;
    state.counts = data.counts;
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
    renderStepNavigation();
    const visible = state.videos.filter((video) =>
      STEP_CONTENT[state.activeStep].statuses.includes(video.status),
    );
    if (!visible.some((video) => video.video_id === state.selectedId)) {
      state.selectedId = visible[0]?.video_id ?? null;
    }
    renderQueue();
    if (state.selectedId !== null) {
      await loadDetail(state.selectedId);
    } else {
      renderDetailEmpty();
    }
  } catch (error) {
    $("#updated-at").textContent = "Could not reach local dashboard";
    showToast(error.message, true);
  }
}

function renderDetailEmpty() {
  state.detailSignature = null;
  const panel = $("#detail-panel");
  panel.replaceChildren();
  const empty = node("div", "detail-empty");
  const step = STEP_CONTENT[state.activeStep];
  empty.append(
    node("div", "empty-icon", state.activeStep === "video" ? "▶" : "↗"),
    node("p", "eyebrow", step.eyebrow),
    node("h2", "", state.activeStep === "video" ? "Your video will appear here." : "Choose a story to continue."),
    node("p", "", STEP_CONTENT[state.activeStep].empty),
  );
  if (state.activeStep === "video") {
    empty.append(navigationButton("Go to Script", "script"));
  } else if (state.activeStep === "script") {
    empty.append(navigationButton("Go to Research", "research"));
  } else if (state.activeStep === "research") {
    empty.append(navigationButton("Go to Discover", "discover"));
  }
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
  if (state.activeStep === "discover") {
    const story = section("Story idea");
    story.append(node("p", "", "Your source is queued. Continue to Research when you are ready to build an evidence-backed dossier."));
    story.append(node("p", "panel-intro", "Run research, drafting and source review in one task. Uses Gemini and stops before rendering."));
    story.append(actionButton("Prepare for Gate 1", "prepare", data.video_id, "button-primary"));
    story.append(navigationButton("Continue to Research", "research"));
    content.append(story);
  } else if (state.activeStep === "research") {
    if (data.status === "DISCOVERED") {
      const research = section("Research this story");
      research.append(node("p", "", "Gather source-backed claims, a timeline, and useful data. A Gemini request is required and may be limited by your current API quota."));
      research.append(actionButton("Prepare for Gate 1", "prepare", data.video_id, "button-primary"));
      research.append(actionButton("Start research", "research", data.video_id, "button-secondary"));
      content.append(research);
    } else if (data.dossier) {
      renderDossier(content, data.dossier);
      content.append(navigationButton("Continue to Script", "script"));
    }
  } else if (state.activeStep === "script") {
    if (data.status === "RESEARCHED") {
      const draft = section("Create a script draft");
      draft.append(node("p", "", data.dossier?.core_thesis || "Research is ready for script packaging."));
      if (hasUncorroboratedEvidence) {
        draft.append(node("p", "review-banner", "Single-source evidence detected. Drafting may use it; fact-checking will be required at Gate 1."));
      }
      draft.append(actionButton(
        hasUncorroboratedEvidence ? "Draft with uncorroborated facts" : "Generate script package",
        "draft",
        data.video_id,
        "button-primary",
      ));
      content.append(draft);
    } else if (data.status === "PACKAGED" && data.script) {
      if (data.script.fact_check_required) {
        content.append(node("p", "review-banner", "Gate 1 fact-check required. Check flagged statements, sources and charts before approving."));
      } else {
        content.append(node("p", "review-banner", "Human review required: check factual claims, citations, narration, and visual direction before approving."));
      }
      renderScript(content, data.script);
      content.append(actionButton("Approve script", "approve-script", data.video_id, "button-warning"));
    }
  } else if (state.activeStep === "video") {
    renderVideoStage(content, data);
  }
  panel.append(content);
}

function navigationButton(label, step) {
  const button = node("button", "button button-secondary", label);
  button.type = "button";
  button.addEventListener("click", () => setActiveStep(step));
  return button;
}

function renderVideoStage(content, data) {
  const videoSection = section("Video output");
  if (data.video_url) {
    const video = node("video", "video-player");
    video.controls = true;
    video.preload = "metadata";
    video.playsInline = true;
    video.src = data.video_url;
    videoSection.append(video);
    const links = node("div", "detail-actions");
    links.append(mediaLink(data.video_url, "Download MP4"));
    if (data.captions_url) links.append(mediaLink(data.captions_url, "Download captions"));
    videoSection.append(links);
    videoSection.append(node("p", "panel-intro", "Your rendered video is stored locally. Review it and its captions before any publishing step."));
    const preview = data.upload_preview;
    if (preview) {
      const readiness = section("YouTube upload check");
      if (preview.error) {
        readiness.append(node("p", "review-banner", preview.error));
      } else {
        readiness.append(node("strong", "", preview.title));
        const details = disclosure("Description, chapters and credits");
        details.append(node("p", "upload-copy", preview.description));
        readiness.append(details);
        if (data.status === "QA_APPROVED") {
          const audience = preview.made_for_kids === null ? "Unset" : preview.made_for_kids ? "Made for kids" : "Not made for kids";
          readiness.append(node("p", "", [audience, preview.thumbnail || "No thumbnail"].join(" · ")));
        }
        for (const warning of preview.warnings) {
          if (data.status === "RENDERED" && warning.startsWith("Audience unset")) continue;
          readiness.append(node("p", "review-banner", warning));
        }
      }
      readiness.append(node("p", "panel-intro", "Local checks only. Approval saves your choices. Upload is a separate step."));
      videoSection.append(readiness);
    }
    if (data.status === "RENDERED") {
      const qa = section("Gate 2 · Human QA approval");
      qa.append(node("p", "", "Confirm the finished video and captions, then record any checklist notes and the synthetic or altered content disclosure."));
      const notes = node("textarea", "input textarea");
      notes.rows = 3;
      notes.maxLength = 5000;
      notes.placeholder = "QA checklist notes (optional)";
      qa.append(notes);
      const disclosureLabel = node("label", "field-label", "Contains altered or synthetic content");
      const disclosure = node("select", "input");
      disclosure.append(new Option("No", "false"), new Option("Yes", "true"));
      disclosureLabel.append(disclosure);
      qa.append(disclosureLabel);
      const audienceLabel = node("label", "field-label", "Audience");
      const audience = node("select", "input");
      audience.required = true;
      audience.append(new Option("Choose an audience", ""), new Option("No, it’s not made for kids", "no"),
        new Option("Yes, it’s made for kids", "yes"));
      audienceLabel.append(audience);
      qa.append(audienceLabel);
      const choices = node("div", "thumbnail-choices");
      if (data.thumbnails.length) {
        qa.append(node("h4", "", "Choose a thumbnail"), choices);
        for (const item of data.thumbnails) {
          const label = node("label");
          const image = node("img");
          image.src = item.url;
          image.alt = "";
          const input = node("input");
          input.type = "radio";
          input.name = "thumbnail";
          input.value = item.index;
          input.checked = item === data.thumbnails[0];
          label.append(image, input, " Option " + item.index);
          choices.append(label);
        }
      }
      const approve = node("button", "button button-warning", "Approve video for upload");
      approve.disabled = Boolean(preview?.error);
      approve.type = "button";
      approve.addEventListener("click", async () => {
        if (!audience.reportValidity()) return;
        const selected = choices.querySelector("input:checked");
        approve.disabled = true;
        try {
          await request(`/api/videos/${data.video_id}/approve-video`, {
            method: "POST",
            body: JSON.stringify({
              notes: notes.value, synthetic_disclosure: disclosure.value === "true",
              made_for_kids: audience.value === "yes", thumbnail_index: selected ? Number(selected.value) : null,
            }),
          });
          showToast("Gate 2 approved. The video is ready for upload.");
          await loadOverview();
        } catch (error) {
          showToast(error.message, true);
          approve.disabled = false;
        }
      });
      qa.append(approve);
      videoSection.append(qa);
    }
  } else if (data.status === "SCRIPT_APPROVED") {
    videoSection.append(node("p", "", "The approved script is ready for 1080p rendering. This step may use configured voice services and requires FFmpeg."));
    videoSection.append(actionButton("Build 1080p video", "build", data.video_id, "button-primary"));
  } else if (data.status === "PACKAGED") {
    videoSection.append(node("p", "", "Review and approve this script before rendering. Rendering remains blocked until you pass Gate 1."));
    videoSection.append(navigationButton("Review script", "script"));
  } else if (["RENDERED", "QA_APPROVED", "UPLOADED", "ANALYZED"].includes(data.status)) {
    videoSection.append(node("p", "review-banner", "This video is marked rendered, but its MP4 is missing from the configured output folder. Check the recent build activity and local run files."));
  } else {
    videoSection.append(node("p", "", "Finish the Research and Script steps first. Video rendering unlocks after script approval."));
    videoSection.append(navigationButton(data.status === "DISCOVERED" ? "Go to Research" : "Go to Script", data.status === "DISCOVERED" ? "research" : "script"));
  }
  content.append(videoSection);
  if (Array.isArray(data.asset_licenses) && data.asset_licenses.length) {
    renderAssetLicenses(content, data.asset_licenses);
  }
}

function mediaLink(url, label) {
  const link = node("a", "button button-secondary", label);
  link.href = url;
  link.download = "";
  return link;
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
        const jobLabels = { prepare: "Research and script review", research: "Research", draft: "Script generation", build: "Video build" };
        showToast(`${jobLabels[action] || "Task"} queued.`);
      } else {
        state.selectedId = videoId;
        if (action === "approve-script") {
          state.activeStep = "video";
          renderStepNavigation();
        }
        showToast("Script approved. Rendering has not started.");
      }
      await loadOverview();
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

function disclosure(title) {
  const element = node("details", "detail-disclosure");
  element.append(node("summary", "subsection-title", title));
  return element;
}

function renderDossier(content, dossier) {
  const research = section("Research dossier");
  research.append(node("p", "", dossier.core_thesis || "No core thesis recorded."));
  if (Array.isArray(dossier.claims) && dossier.claims.length) {
    const claims = disclosure(`Evidence claims · ${dossier.claims.length}`);
    dossier.claims.forEach((claim) => claims.append(renderClaim(claim)));
    research.append(claims);
  }
  if (Array.isArray(dossier.timeline) && dossier.timeline.length) {
    const timeline = disclosure(`Timeline · ${dossier.timeline.length}`);
    dossier.timeline.forEach((claim) => {
      const card = renderClaim(claim);
      if (claim.date) card.prepend(node("div", "scene-header", claim.date));
      timeline.append(card);
    });
    research.append(timeline);
  }
  if (Array.isArray(dossier.counter_arguments) && dossier.counter_arguments.length) {
    const counterArguments = disclosure(`Counter-arguments · ${dossier.counter_arguments.length}`);
    dossier.counter_arguments.forEach((claim) => counterArguments.append(renderClaim(claim)));
    research.append(counterArguments);
  }
  if (Array.isArray(dossier.chart_datasets) && dossier.chart_datasets.length) {
    const datasets = disclosure(`Sourced datasets · ${dossier.chart_datasets.length}`);
    dossier.chart_datasets.forEach((dataset) => {
      const card = node("article", "claim-card");
      card.append(node("p", "claim-text", `${dataset.title} · ${dataset.chart_type} · ${dataset.unit}`));
      (dataset.points || []).forEach((point) => card.append(renderClaim(point)));
      datasets.append(card);
    });
    research.append(datasets);
  }
  if (Array.isArray(dossier.source_urls) && dossier.source_urls.length) {
    const sources = disclosure(`Grounding sources · ${dossier.source_urls.length}`);
    dossier.source_urls.forEach((url) => {
      const line = node("p");
      line.append(safeLink(url));
      sources.append(line);
    });
    research.append(sources);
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
  const review = script.editorial_review;
  if (review) {
    const panel = section("Source review");
    panel.append(node("p", review.status === "checked" ? "panel-intro" : "review-banner", review.message));
    if (review.model) panel.append(node("p", "panel-intro", "Reviewed by " + review.model + " using saved excerpts. Quotes are checked locally. The model can still misinterpret them."));
    const evidence = disclosure("Sections with matching excerpts");
    const findings = review.findings || [];
    for (const finding of findings) {
      const title = finding.scene_id ? "Scene " + finding.scene_id : "Title, hook and thumbnails";
      const card = node("article", "claim-card");
      card.append(node("strong", "", title + " · " + finding.verdict));
      card.append(node("p", "", finding.reason));
      for (const citation of finding.citations) {
        const url = review.source_urls[citation.source_id];
        card.append(node("blockquote", "claim-text", citation.quote));
        card.append(safeLink(url, citation.fact_ref + " · " + hostname(url)));
      }
      (finding.verdict === "supported" ? evidence : panel).append(card);
    }
    if (findings.some(f => f.verdict === "supported")) panel.append(evidence);
    for (const change of script.adjustments || []) panel.append(node("p", "panel-intro", change));
    content.append(panel);
  }
  const packageSection = section("Script package");
  packageSection.append(node("p", "", `Selected title: ${script.selected_title || "—"} · ${script.narration_word_count || 0} narration words · ${script.format_style || "format not set"}`));
  if (script.hook_30s_text) {
    packageSection.append(node("h4", "subsection-title", "Opening hook"));
    packageSection.append(node("p", "", script.hook_30s_text));
  }
  if (Array.isArray(script.title_variants)) {
    const titles = disclosure(`Title options · ${script.title_variants.length}`);
    script.title_variants.forEach((title) => titles.append(node("p", "claim-text", title)));
    packageSection.append(titles);
  }
  if (Array.isArray(script.thumbnail_concepts)) {
    const concepts = disclosure(`Thumbnail concepts · ${script.thumbnail_concepts.length}`);
    script.thumbnail_concepts.forEach((concept) => {
      const card = node("article", "concept-card");
      card.append(node("p", "claim-text", concept.visual_concept || ""));
      card.append(node("p", "scene-visual", concept.text_overlay || ""));
      if (concept.fact_ref) card.append(node("span", "mono", `Fact: ${concept.fact_ref}`));
      concepts.append(card);
    });
    packageSection.append(concepts);
  }
  if (script.description) {
    packageSection.append(node("h4", "subsection-title", "Description"));
    packageSection.append(node("p", "", script.description));
  }
  if (Array.isArray(script.review_flags) && script.review_flags.length) {
    const flags = disclosure(`Review flags · ${script.review_flags.length}`);
    script.review_flags.forEach((flag) => flags.append(node("p", "review-banner", flag)));
    packageSection.append(flags);
  }
  if (Array.isArray(script.scenes)) {
    const scenes = disclosure(`Scenes · ${script.scenes.length}`);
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
      scenes.append(card);
    });
    packageSection.append(scenes);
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
    const signature = JSON.stringify([state.activeStep, data]);
    if (signature === state.detailSignature) return;
    state.detailSignature = signature;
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

function healthRows(selector, entries, labels) {
  const rows = Object.entries(entries).map(([key, value]) => {
    const row = node("div", "health-row");
    const text = labels ? labels[Number(value)] : value;
    row.append(node("span", "", key), node("strong", labels && !value ? "missing" : "", text));
    return row;
  });
  $(selector).replaceChildren(...rows);
}

function storageSize(bytes) {
  if (bytes === null) return "Unavailable";
  if (bytes < 1024) return bytes + " B";
  const power = Math.min(4, Math.floor(Math.log2(bytes) / 10));
  return (bytes / 1024 ** power).toFixed(1) + " " + ["B", "KiB", "MiB", "GiB", "TiB"][power];
}

const limitForm = $("#usage-form");
const limitInput = $("#daily-limit");
const limitSave = limitForm.querySelector("button");

function renderUsage({today, month, day, daily_limit, breakdown}) {
  $("#usage-date").textContent = day;
  const cap = daily_limit === null ? "No cap" : daily_limit.toLocaleString();
  const estimate = today.priced === today.requests && today.estimated_inr !== null
    ? "₹" + today.estimated_inr.toFixed(4) : "Unavailable";
  healthRows("#usage-today", {
    "Today's requests": today.requests.toLocaleString() + " / " + cap,
    "Reported tokens": today.measured ? today.tokens.toLocaleString() : "—",
    "Failures · Retries · Switches": [today.failed, today.retries, today.fallbacks].join(" · "),
    "Estimated token cost": estimate,
    "Month to date": month.requests.toLocaleString() + " calls · " + month.tokens.toLocaleString() + " tokens",
  });
  const details = $("#usage-details");
  details.replaceChildren();
  for (const entry of breakdown) {
    const row = node("div", "health-row");
    const title = entry.video_id ? "Video #" + entry.video_id : "Discovery";
    row.append(node("span", "", [title, entry.task, entry.model].join(" · ")),
      node("strong", "", entry.requests + (entry.requests === 1 ? " call" : " calls")));
    details.append(row);
  }
  if (!breakdown.length) details.append(node("p", "", "No calls recorded today."));
  details.append(node("p", "", "Token counts reported for " + today.measured + " of " + today.requests +
    " calls. " + today.pending + " pending or interrupted. Cost estimates require local model rates and exclude search fees."));
  limitInput.value = daily_limit ?? "";
  limitInput.disabled = limitSave.disabled = false;
}

limitForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = $("#limit-message");
  const value = limitInput.value === "" ? null : limitInput.valueAsNumber;
  if (value !== null && !Number.isSafeInteger(value)) {
    message.textContent = "Enter a smaller whole number.";
    return;
  }
  limitInput.disabled = limitSave.disabled = true;
  try {
    const usage = await request("/api/settings/gemini", {
      method: "POST", body: JSON.stringify({daily_limit: value}),
    });
    renderUsage(usage);
    message.textContent = "Saved for dashboard and command line.";
  } catch (error) {
    message.textContent = error.message;
  } finally {
    limitInput.disabled = limitSave.disabled = false;
  }
});

async function checkHealth(backup = false) {
  const status = $("#health-status");
  const run = $("#health-run");
  const save = $("#health-backup");
  if (run.disabled) return;
  run.disabled = save.disabled = true;
  status.textContent = backup ? "Verifying backup…" : "Checking workspace…";
  let saved = false;
  try {
    if (backup) {
      await request("/api/actions/backup", {method: "POST", body: "{}"});
      saved = true;
    }
    const {tools, oauth, keys, storage, latest_backup, daily_backup, gemini} = await request("/api/health");
    renderUsage(gemini);
    $("#limit-message").textContent = "";
    $("#daily-backup").textContent = daily_backup
      ? "Today's automatic backup is available."
      : "No automatic copy yet today. The dashboard checks at startup and hourly.";
    const libraries = tools["YouTube libraries"];
    delete tools["YouTube libraries"];
    healthRows("#health-youtube", {"Python libraries": libraries, ...oauth}, ["Missing", "Found"]);
    healthRows("#health-keys", keys, ["Not set", "Configured"]);
    healthRows("#health-tools", tools, ["Missing", "Found"]);
    healthRows("#health-storage", Object.fromEntries(
      Object.entries(storage).map(([name, bytes]) => [name, storageSize(bytes)])
    ));
    $("#health-next").textContent = !libraries
      ? 'In the project environment, run python -m pip install -e ".[youtube]"'
      : !oauth["Desktop client"] ? "Save the Google Desktop app client JSON as data/youtube_client_secrets.json or set YOUTUBE_CLIENT_SECRETS_PATH."
      : !oauth["Saved token"] ? "Sign in without uploading. In the project environment run python -m yt_tier1_engine youtube-connect"
      : "Files found. Verify the channel with python -m yt_tier1_engine youtube-connect";
    $("#health-latest").textContent = latest_backup ? "Latest manual · backups/" + latest_backup : "No manual backup yet.";
    status.textContent = (saved ? "Backup verified · " : "Checked · ") + new Date().toLocaleTimeString();
  } catch (error) {
    status.textContent = (saved ? "Backup verified. Refresh failed. " : "") + error.message;
  } finally {
    run.disabled = save.disabled = false;
  }
}

function openHealth() {
  setConnectionsOpen(false);
  $("#health").showModal();
  checkHealth();
}
$("#health-open").addEventListener("click", openHealth);
$("#health-run").addEventListener("click", () => checkHealth());
$("#health-backup").addEventListener("click", () => checkHealth(true));
document.querySelectorAll(".step-tab").forEach((tab) => {
  tab.addEventListener("click", () => setActiveStep(tab.dataset.step));
});

const connectionsToggle = $("#connections-toggle");
const connectionsPopover = $("#connections-popover");
const connectionsClose = $("#connections-close");
function setConnectionsOpen(open) {
  connectionsPopover.hidden = !open;
  connectionsToggle.setAttribute("aria-expanded", String(open));
}
connectionsToggle.addEventListener("click", () => {
  setConnectionsOpen(connectionsPopover.hidden);
});
connectionsClose.addEventListener("click", () => setConnectionsOpen(false));
document.addEventListener("pointerdown", (event) => {
  if (!connectionsPopover.hidden && !event.target.closest(".connections-wrap")) {
    setConnectionsOpen(false);
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !connectionsPopover.hidden) {
    setConnectionsOpen(false);
    connectionsToggle.focus();
  }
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
if (location.hash === "#settings") openHealth();
window.setInterval(loadOverview, 4000);
