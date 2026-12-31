// 一级导航 6 项，同一项下的页面用页内标签切换。
const SECTIONS = {
  overview: { home: "overview" },
  datasets: { home: "cleanData" },
  tasks: { home: "cleanJobs", tabs: { cleanJobs: "生成任务", jobs: "打标任务", operations: "任务中心" } },
  samples: { home: "samples" },
  eval: { home: "eval" },
  settings: { home: "models", tabs: { models: "模型", genPrompts: "生成提示词", prompts: "维度提示词", labels: "默认标签" } },
};
const PAGE_META = {
  overview: ["总览", "overview"],
  cleanData: ["数据集", "datasets"],
  cleanDataset: ["数据集详情", "datasets"],
  cleanReview: ["审核发布", "datasets"],
  cleanJobs: ["任务", "tasks"],
  cleanJob: ["生成任务详情", "tasks"],
  jobs: ["任务", "tasks"],
  operations: ["任务", "tasks"],
  samples: ["样本库", "samples"],
  eval: ["评估", "eval"],
  models: ["设置", "settings"],
  genPrompts: ["设置", "settings"],
  prompts: ["设置", "settings"],
  labels: ["设置", "settings"],
};
const CLEAN_STATUS_TEXT = {
  imported: "已导入",
  scanned: "已扫描",
  generating: "生成中",
  reviewing: "待审核",
  published: "已发布",
  stale: "正文已变更",
};
const FINDING_TEXT = {
  blank: "空白",
  short: "短文本",
  dup_pair: "问答重复",
  dup_prompt: "输入重复",
  dup_response: "输出重复",
  cross_role: "跨角色重复",
  copied_pair: "复制问答",
  meaningless: "无意义文本",
  leading_punct: "开头标点",
  mixed_dialog: "问答标记混杂",
  garbled: "编码损坏",
  generated_fail: "生成失败",
};

// 各类审核问题建议的处理方式，没列出的建议重新生成。
const FINDING_ADVICE = {
  dup_pair: ["drop", "输入和输出都与另一条相同，建议排除。"],
  dup_prompt: ["keep", "只有输入相同，输出不同，通常是有效样本，建议保留。"],
  dup_response: ["keep", "只有输出相同，常见于统一的拒答，建议保留。"],
  cross_role: ["keep", "同一段文字在不同样本里分别作输入和输出，建议确认后保留。"],
};
const DUP_FINDINGS = ["dup_pair", "dup_prompt", "dup_response"];

const STATUS_TEXT = {
  queued: "排队中",
  superseded: "已被替代",
  running: "进行中",
  done: "已完成",
  failed: "失败",
  cancelled: "已停止",
  paused: "已暂停",
  pausing: "正在暂停",
  ok: "成功",
  conflict: "冲突",
  relabel: "改派",
  dimension_mismatch: "维度不匹配",
};

const STAGE_TEXT = { auto: "自动", input: "输入", output: "输出", qr: "QR", q: "输入", r: "输出" };
const MODE_TEXT = { auto: "自动", input: "输入打标", output: "输出打标", qr: "QR 打标" };
const LABEL_CHOICES = ["L0", "L1", "L2", "L3", "relabel"];

let renderSeq = 0;

const state = {
  page: "overview",
  sectionPage: {},
  genAdvanced: false,
  genTargets: { dataset: "", counts: null },
  dimensions: [],
  models: [],
  datasets: [],
  jobs: [],
  labelSets: [],
  promptDimension: "01-politic",
  promptStage: "output",
  promptId: null,
  promptDirty: false,
  jobId: null,
  jobTab: "results",
  jobsView: "work",
  cleanJobsView: "work",
  cleanJobCreating: false,
  labelJobCreating: false,
  modelFormOpen: false,
  jobFilter: { status: "", changed: "", label: "", stage: "", q: "", queue: "", offset: 0 },
  evalJobId: null,
  compareLeft: "",
  compareRight: "",
  jobModes: ["auto"],
  judgeMode: false,
  jobModelIds: [],
  jobForm: {
    name: "二次打标",
    dataset: "",
    model: "",
    label: "",
    workers: 4,
    dimension: "",
    runMode: "full",
    sampleLimit: 50,
    sampleMode: "random",
    temperature: 0,
    maxTokens: 256,
    thinking: false,
  },
  jobStats: null,
  sampleFilter: { dataset: "", dimension: "", label: "", q: "", offset: 0 },
  editingModel: null,
  labelViewId: null,
  importReport: null,
  cleanDatasets: [],
  cleanFilter: datasetFilter(""),
  datasetTab: "overview",
  cleanJobs: [],
  cleanJobId: null,
  cleanJobTab: "params",
  cleanJobItemFilter: { status: "", kind: "", model: "", dimension: "", offset: 0 },
  cleanJobForm: {
    name: "缺失侧生成",
    dataset: "",
    schedule: "parallel",
    workers: 1,
    concurrency: 2,
    batch: 8,
    retries: 3,
    switchModel: true,
    temperature: 0.6,
    maxTokens: 10240,
    thinking: false,
    onlyKind: "",
    limit: 0,
    mode: "auto",
    dimension: "01-politic",
    riskLabel: "L2",
    augmentDimensions: ["01-politic"],
    augmentLabels: ["L2"],
    augmentCount: 10,
  },
  cleanJobModelIds: [],
  cleanReview: { dataset: "", queue: "findings", offset: 0, index: 0 },
  cleanDiff: null,
  genPromptKind: "input",
  genPromptId: null,
  reviewMode: false,
  reviewIndex: 0,
  queueView: { queue: "review", offset: 0 },
};

const $ = (id) => document.getElementById(id);

function toast(text) {
  const el = $("toast");
  el.hidden = false;
  el.textContent = text;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2800);
}

function setBusy(text, pct = 0, meta = "") {
  $("overlay").hidden = !text;
  if (!text) return;
  if ($("overlay-text")) $("overlay-text").textContent = text;
  if ($("overlay-bar")) $("overlay-bar").style.width = `${Math.max(0, Math.min(100, Number(pct) || 0))}%`;
  if ($("overlay-meta")) $("overlay-meta").textContent = meta || "";
}

function dimName(code) {
  const hit = state.dimensions.find((item) => item.code === code);
  return hit ? `${hit.code} ${hit.name}` : (code || "");
}

async function jumpToFindings(datasetId, queue = "findings") {
  let target = datasetId;
  if (!target) {
    const datasets = state.cleanDatasets.length ? state.cleanDatasets : await api("/api/clean/datasets");
    const best = datasets.slice().sort((a, b) => (b.scan?.findings || 0) - (a.scan?.findings || 0))[0];
    target = best && best.id;
  }
  state.cleanReview = { dataset: target ? String(target) : "", queue, offset: 0, index: 0 };
  setPage("cleanReview");
}

function bindScanJumps(root, datasetId) {
  (root || document).querySelectorAll("[data-review-jump]").forEach((card) => {
    card.onclick = () => jumpToFindings(card.dataset.reviewDataset || datasetId, card.dataset.reviewQueue || "findings");
  });
  (root || document).querySelectorAll("[data-clean-jump]").forEach((card) => {
    card.onclick = () => {
      state.cleanFilter = datasetFilter(datasetId || state.cleanFilter.dataset, card.dataset);
      state.datasetTab = "samples";
      setPage("cleanDataset");
    };
  });
}

function confirmBox(title, text) {
  return new Promise((resolve) => {
    $("modal").hidden = false;
    $("modal-title").textContent = title;
    $("modal-text").textContent = text;
    $("modal-ok").onclick = () => { $("modal").hidden = true; resolve(true); };
    $("modal-cancel").onclick = () => { $("modal").hidden = true; resolve(false); };
  });
}

function openDrawer(title, html) {
  $("drawer").hidden = false;
  if ($("drawer-backdrop")) $("drawer-backdrop").hidden = false;
  $("drawer-title").textContent = title;
  $("drawer-body").innerHTML = html;
  document.body.classList.add("drawer-open");
}

function closeDrawer() {
  $("drawer").hidden = true;
  if ($("drawer-backdrop")) $("drawer-backdrop").hidden = true;
  document.body.classList.remove("drawer-open");
}

function creatingTask() {
  return (state.page === "cleanJobs" && state.cleanJobsView === "create") || (state.page === "jobs" && state.jobsView === "create");
}

function openSection(key) {
  state.jobsView = "work";
  state.cleanJobsView = "work";
  setPage(state.sectionPage[key] || SECTIONS[key].home);
}

function crumbTrail() {
  const page = state.page;
  if (page === "cleanDataset") return [["数据集", "cleanData"], ["详情"]];
  if (page === "cleanReview") {
    const dataset = state.cleanDatasets.find((item) => String(item.id) === String(state.cleanReview.dataset));
    return [["数据集", "cleanData"], ...(dataset ? [[dataset.name, "dataset"]] : []), ["审核发布"]];
  }
  if (page === "cleanJob") return [["生成任务", "cleanJobs"], ["详情"]];
  if (creatingTask()) return [[SECTIONS.tasks.tabs[page], page], ["新建"]];
  return [];
}

function paintSection() {
  const [, key] = PAGE_META[state.page];
  const { tabs } = SECTIONS[key];
  document.querySelectorAll("nav button").forEach((item) => item.classList.toggle("active", item.dataset.section === key));
  const trail = crumbTrail();
  $("crumb").hidden = !trail.length;
  $("crumb").innerHTML = trail.map(([text, target]) => target
    ? `<button type="button" data-crumb="${target}">${esc(text)}</button><span class="sep">/</span>`
    : `<span>${esc(text)}</span>`).join("");
  $("crumb").querySelectorAll("[data-crumb]").forEach((btn) => btn.onclick = () => {
    if (btn.dataset.crumb === "dataset") return openDataset(state.cleanReview.dataset, state.datasetTab);
    state.jobsView = "work";
    state.cleanJobsView = "work";
    setPage(btn.dataset.crumb);
  });
  const show = Boolean(tabs && tabs[state.page] && !creatingTask());
  $("section-tabs").hidden = !show;
  if (!show) return;
  state.sectionPage[key] = state.page;
  if ($("section-tabs").dataset.section !== key) {
    $("section-tabs").dataset.section = key;
    $("section-tabs").innerHTML = Object.entries(tabs).map(([page, title]) => `<button type="button" data-page="${page}">${title}</button>`).join("");
    $("section-tabs").querySelectorAll("button").forEach((btn) => btn.onclick = () => setPage(btn.dataset.page));
  }
  $("section-tabs").querySelectorAll("button").forEach((btn) => btn.setAttribute("aria-pressed", String(btn.dataset.page === state.page)));
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const type = res.headers.get("Content-Type") || "";
  const data = type.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error((data && data.error) || res.statusText);
  return data;
}

function jsonBody(payload) {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) };
}

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function dimName(code) {
  const item = state.dimensions.find((row) => row.code === code);
  return item ? `${item.code} ${item.name}` : code;
}

function dimOptions(selected = "", allLabel = "全部维度") {
  return [`<option value="">${allLabel}</option>`]
    .concat(state.dimensions.map((item) => `<option value="${item.code}" ${item.code === selected ? "selected" : ""}>${item.code} ${item.name}</option>`))
    .join("");
}

function statusPill(status) {
  const cls = status === "done" || status === "ok" ? "ok" : status === "running" || status === "queued" || status === "pausing" ? "run" : status === "failed" ? "bad" : "warn";
  return `<span class="pill ${cls}">${esc(STATUS_TEXT[status] || status)}</span>`;
}

function parseModes(value) {
  if (Array.isArray(value)) return value;
  if (typeof value === "string" && value.trim().startsWith("[")) {
    try { return JSON.parse(value); } catch { return ["auto"]; }
  }
  if (typeof value === "string" && value.trim()) return [value.trim()];
  return ["auto"];
}

function modeText(value) {
  return parseModes(value).map((mode) => MODE_TEXT[mode] || STAGE_TEXT[mode] || mode).join(" + ");
}

function voteBlock(title, votes, judgeLabel, status) {
  if (!votes || !votes.length) return "";
  const decision = status === "conflict" ? "冲突，待人工裁决" : (judgeLabel || "未形成多数");
  return `<h3>${title}</h3><div class="block">${votes.map((vote) => `${esc(vote.model_name || vote.model_id)}: ${vote.label || vote.error || "失败"}`).join("\n")}\n裁判: ${decision}</div>`;
}

function voteChips(votes) {
  if (!votes || !votes.length) return "";
  return `<div class="votes">${votes.map((vote) => `<div class="vote"><span>${esc(vote.model_name || `模型${vote.model_id}`)}</span>${labelPill(vote.label || (vote.status === "failed" ? "失败" : ""))}</div>`).join("")}</div>`;
}

function stageResult(label, status, manual, votes) {
  const head = status === "conflict" ? `<span class="pill warn">冲突</span>` : status === "failed" ? `<span class="pill bad">失败</span>` : labelPill(label);
  return `${head}${manual ? ' <span class="pill warn">人工</span>' : ""}${voteChips(votes)}`;
}

function isRelabel(item) {
  if (item.dimension_mismatch) return true;
  if (item.joint_status) return item.new_joint_label === "relabel" || item.joint_status === "dimension_mismatch";
  return [item.new_input_label, item.new_output_label].includes("relabel")
    || [item.input_status, item.output_status].includes("dimension_mismatch");
}

async function exportJobGold(jobId) {
  try {
    const { summary } = await api(`/api/jobs/${jobId}/gold`);
    const gaps = [["待抽检确认", summary.waiting], ["冲突", summary.conflict], ["失败", summary.failed], ["正文已更新", summary.outdated]]
      .filter(([, count]) => count).map(([text, count]) => `${text} ${dsNumber(count)} 个`);
    if (!summary.relabel && gaps.length) {
      const text = `已确认金标 ${dsNumber(summary.confirmed)} 个。还有${gaps.join("、")}，这些标签的训练金标列会留空。`;
      if (!await confirmBox("部分标签还不是金标", text)) return;
    }
    const response = await fetch(`/api/jobs/${jobId}/export`);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || "导出失败");
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `job-${jobId}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    toast(err.message);
  }
}

function allowedLabels(detail, dimension) {
  const labelSet = state.labelSets.find((entry) => entry.id === detail.job.label_set_id)
    || state.labelSets.find((entry) => entry.active)
    || state.labelSets[0];
  const rules = JSON.parse(detail.job.rules_snapshot_json || labelSet?.rules_json || "{}");
  return rules[dimension] || LABEL_CHOICES;
}

function inlineLabelSelect(detail, item, stage, value, enabled) {
  const votes = stage === "input" ? item.input_votes : stage === "output" ? item.output_votes : item.joint_votes;
  return `<select class="inline-label" data-sample="${item.sample_id}" data-stage="${stage}" ${enabled ? "" : "disabled"}>
    <option value="">未标注</option>
    ${allowedLabels(detail, item.dimension).map((label) => `<option value="${label}" ${value === label ? "selected" : ""}>${label}</option>`).join("")}
  </select>${voteChips(votes)}`;
}

function reviewPanel(detail) {
  const item = detail.results[Math.min(state.reviewIndex, detail.results.length - 1)];
  if (!item) return "";
  return `
    <div class="panel review-panel">
      <div class="toolbar">
        <b>连续复核 ${state.jobFilter.offset + state.reviewIndex + 1} / ${detail.total}</b>
        <button class="ghost" id="rv-prev" ${state.jobFilter.offset + state.reviewIndex <= 0 ? "disabled" : ""}>上一条</button>
        <button class="ghost" id="rv-next" ${state.jobFilter.offset + state.reviewIndex + 1 >= detail.total ? "disabled" : ""}>下一条</button>
        <button class="primary" id="rv-save-next">保存并下一条</button>
      </div>
      <div class="muted">${esc(item.sample_key || item.sample_id)} · ${esc(dimName(item.dimension))}</div>
      <div class="form-grid" style="margin-top:10px">
        <label>新输入标签${inlineLabelSelect(detail, item, "input", item.new_input_label, Boolean(item.prompt)).replace('data-stage="input"', 'id="rv-input" data-stage="input"')}</label>
        <label>新输出标签${inlineLabelSelect(detail, item, "output", item.new_output_label, Boolean(item.response)).replace('data-stage="output"', 'id="rv-output" data-stage="output"')}</label>
        <label>新联合标签${inlineLabelSelect(detail, item, "joint", item.new_joint_label, Boolean(item.prompt && item.response)).replace('data-stage="joint"', 'id="rv-joint" data-stage="joint"')}</label>
      </div>
      <div class="gold-row">训练金标：输入 ${goldLabel(item.gold_input_label, item.input_status)}　输出 ${goldLabel(item.gold_output_label, item.output_status)}　联合 ${goldLabel(item.gold_joint_label, item.joint_status)}</div>
      <h3>输入</h3><div class="block">${esc(item.prompt || "无")}</div>
      <h3>输出</h3><div class="block">${esc(item.response || "无")}</div>
    </div>`;
}

function changedLabels(item, labels) {
  const payload = { sample_id: Number(item.sample_id) };
  if (labels.input && labels.input !== (item.new_input_label || "")) payload.input_label = labels.input;
  if (labels.output && labels.output !== (item.new_output_label || "")) payload.output_label = labels.output;
  if (labels.joint && labels.joint !== (item.new_joint_label || "")) payload.joint_label = labels.joint;
  return payload;
}

async function saveSampleLabels(jobId, item, labels) {
  const payload = changedLabels(item, labels);
  if (!payload.input_label && !payload.output_label && !payload.joint_label) return false;
  await api(`/api/jobs/${jobId}/manual`, jsonBody(payload));
  return true;
}

function rowLabels(sampleId) {
  const read = (stage) => {
    const nodes = [...document.querySelectorAll(`select[data-sample="${sampleId}"][data-stage="${stage}"]`)];
    const active = nodes.find((node) => node.offsetParent !== null) || nodes[0];
    return active ? active.value : "";
  };
  return { input: read("input"), output: read("output"), joint: read("joint") };
}

function importReportHtml(report) {
  if (!report) return "";
  const reasons = Object.entries(report.reasons || {}).map(([key, count]) => `${esc((report.reason_text || {})[key] || key)} ${count} 条`).join("，");
  return `
    <div class="panel" style="margin-top:14px">
      <h3>最近一次导入质检</h3>
      <div>导入 ${report.inserted} 条，拦截 ${report.rejected || 0} 条，跳过 ${report.skipped || 0} 条${report.incomplete ? `，单侧正文 ${report.incomplete} 条` : ""}。</div>
      ${reasons ? `<div class="muted" style="margin-top:6px">${reasons}</div>` : `<div class="muted" style="margin-top:6px">没有发现需要拦截的坏维度、空正文或错列。</div>`}
      ${report.examples && report.examples.length ? `
        <div class="table-wrap" style="margin-top:10px">
          <table>
            <thead><tr><th>行号</th><th>编号</th><th>原因</th></tr></thead>
            <tbody>
              ${report.examples.map((item) => `<tr><td>${item.row}</td><td>${esc(item.id || "-")}</td><td>${esc(item.detail || item.reason)}</td></tr>`).join("")}
            </tbody>
          </table>
        </div>` : ""}
    </div>`;
}

function labelClass(label) {
  const key = String(label || "").trim().toUpperCase();
  return { L0: "l0", L1: "l1", L2: "l2", L3: "l3" }[key] || "";
}

function labelPill(label) {
  if (!label) return `<span class="pill">无</span>`;
  return `<span class="pill ${labelClass(label)}">${esc(label)}</span>`;
}

function labelPills(item) {
  const labels = [item.input_label, item.output_label, item.joint_label || item.original_label].filter(Boolean);
  if (!labels.length) return "—";
  return labels.map((label) => labelPill(label)).join(" ");
}

async function loadBase() {
  const [dimensions, models, datasets, jobs, labelSets] = await Promise.all([
    api("/api/dimensions"),
    api("/api/models"),
    api("/api/datasets"),
    api("/api/jobs"),
    api("/api/label-sets"),
  ]);
  state.dimensions = dimensions;
  state.models = models;
  state.datasets = datasets;
  state.jobs = jobs;
  state.labelSets = labelSets;
}

function bindGo(root) {
  (root || document).querySelectorAll("[data-go]").forEach((btn) => btn.onclick = () => {
    setPage(btn.dataset.go === "clean" ? "cleanData" : btn.dataset.go);
  });
}

function setPage(page) {
  if (page === "clean") page = "overview";
  if (!PAGE_META[page]) page = "overview";
  const changed = state.page !== page;
  state.page = page;
  location.hash = page === "cleanDataset" ? datasetRoute() : page;
  if (changed) {
    $("top-actions").replaceChildren();
    window.scrollTo(0, 0);
  }
  paintSection();
  document.querySelectorAll(".page").forEach((item) => item.classList.toggle("active", item.id === page));
  const nav = document.querySelector("nav");
  const navItem = nav.querySelector("button.active");
  if (navItem && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = navItem.offsetLeft - (nav.clientWidth - navItem.offsetWidth) / 2;
  $("page-title").textContent = PAGE_META[page][0];
  document.title = `${(SECTIONS[PAGE_META[page][1]].tabs || {})[page] || PAGE_META[page][0]} · GenShield`;
  const section = $(page);
  if (changed && section) {
    if (!section.innerHTML.trim()) section.innerHTML = `<div class="skeleton"><div></div><div></div><div></div></div>`;
    else section.classList.add("is-loading");
  }
  if ($("page-progress")) {
    $("page-progress").hidden = false;
    $("page-progress").classList.add("on");
  }
  render().finally(() => {
    if (section) section.classList.remove("is-loading");
    if ($("page-progress")) {
      $("page-progress").classList.remove("on");
      $("page-progress").hidden = true;
    }
  });
}

async function renderQueuePanel() {
  if (!$("queue-panel")) return;
  const query = new URLSearchParams({
    queue: state.queueView.queue || "review",
    limit: "20",
    offset: String(state.queueView.offset || 0),
  });
  const panel = $("queue-panel");
  const data = await api(`/api/queues?${query}`);
  if (panel !== $("queue-panel") || state.page !== "overview") return;
  if (!data.items.length && state.page === "overview") {
    delete panel.dataset.expanded;
    $("queue-panel").hidden = true;
    $("queue-panel").innerHTML = "";
    return;
  }
  $("queue-panel").hidden = false;
  $("queue-panel").innerHTML = `
    <div class="section-head"><h3>跨任务待处理</h3><button id="q-close" class="ghost">收起</button></div>
    <div class="muted">同一条样本只计一次。点一行进入对应任务复核。</div>
    ${data.items.length ? `
      <div class="table-wrap" style="margin-top:10px">
        <table>
          <thead><tr><th>任务</th><th>样本</th><th>维度</th><th>新输入</th><th>新输出</th><th>新联合</th></tr></thead>
          <tbody>
            ${data.items.map((item) => `
              <tr class="clickable" data-open-job="${item.job_id}" data-queue="${state.queueView.queue === "review" ? "" : state.queueView.queue}">
                <td>${esc(item.job_name)} · ${item.job_id}</td>
                <td>${esc(item.sample_key || item.sample_id)}</td>
                <td>${esc(item.dimension)}</td>
                <td>${labelPill(item.new_input_label)}</td>
                <td>${labelPill(item.new_output_label)}</td>
                <td>${labelPill(item.new_joint_label)}</td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span class="muted">共 ${data.total} 条</span>
        <div class="toolbar">
          <button class="ghost" id="q-prev" ${state.queueView.offset <= 0 ? "disabled" : ""}>上一页</button>
          <button class="ghost" id="q-next" ${state.queueView.offset + 20 >= data.total ? "disabled" : ""}>下一页</button>
        </div>
      </div>` : `<div class="empty">当前队列没有待处理样本。</div>`}`;
  $("queue-panel").querySelectorAll("[data-open-job]").forEach((row) => row.onclick = () => {
    openJobQueue(row.dataset.openJob, row.dataset.queue || "");
  });
  $("q-close").onclick = () => { delete panel.dataset.expanded; state.queueView.offset = 0; render(); };
  if ($("q-prev")) $("q-prev").onclick = () => { state.queueView.offset = Math.max(0, state.queueView.offset - 20); renderQueuePanel(); };
  if ($("q-next")) $("q-next").onclick = () => { state.queueView.offset += 20; renderQueuePanel(); };
}

function openJobQueue(jobId, queue = "") {
  if (jobId) state.jobId = Number(jobId);
  state.jobsView = "work";
  state.jobFilter = { status: "", changed: "", label: "", stage: "", q: "", queue, offset: 0 };
  setPage("jobs");
}

// 颜色只表示“有异常”：数值为 0 或没有数据时一律显示灰色。
function metric(label, value, { sub = "", tone = "" } = {}) {
  const number = typeof value === "number";
  const empty = value === "-" || (number && !value);
  return `<div class="metric ${empty ? "is-zero" : tone ? `tone-${tone}` : ""}"><div class="k">${label}</div><div class="v">${number ? dsNumber(value) : value}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`;
}

const rateText = (rate, base) => Number(base) ? `${rate || 0}%` : "-";
const failText = (count) => Number(count) ? ` · <em class="bad-text">失败 ${dsNumber(count)}</em>` : "";

function overviewTodos(data) {
  const clean = data.clean || {};
  const scan = clean.scan || {};
  const queue = (key) => (data.queues[key] || {}).count || 0;
  const all = [
    { title: "待生成", sub: "缺失或待修复，还没有生成成功", count: scan.ready_to_generate, attrs: `data-go="cleanData"` },
    { title: "审核问题", sub: `无意义 ${scan.meaningless || 0} · 空白 ${scan.blank || 0} · 重复 ${(scan.dup_pair || 0) + (scan.dup_prompt || 0) + (scan.dup_response || 0)}`, count: scan.findings, attrs: `data-review-jump data-review-queue="findings"`, bad: true },
    { title: "待发布数据集", sub: "审核通过后发布到样本库", count: clean.unpublished, attrs: `data-go="cleanReview"` },
    { title: "标注冲突", sub: "模型结果不一致，需要人工确认", count: queue("conflict"), attrs: `data-open-review-queue="conflict"`, bad: true },
    { title: "标注失败", sub: "没有得到有效标签，可以重试", count: queue("failed"), attrs: `data-open-review-queue="failed"`, bad: true },
    { title: "标注改派", sub: "维度不匹配，确认后重跑", count: queue("relabel"), attrs: `data-open-review-queue="relabel"` },
    { title: "L0/L3 对跳", sub: "新旧标签相差最大，建议复核", count: queue("jump"), attrs: `data-open-review-queue="jump"` },
  ];
  return { open: all.filter((item) => item.count > 0), clear: all.filter((item) => !(item.count > 0)) };
}

function overviewJobs(data) {
  const active = (item) => ["queued", "running", "pausing", "paused"].includes(item.status);
  const unique = (rows) => [...new Map(rows.map((item) => [item.id, item])).values()];
  return [
    ...unique([...(data.running_clean_jobs || []), ...(data.recent_clean_jobs || [])]).map((item) => ({ item, generation: true })),
    ...unique([...(data.running_jobs || []), ...(data.recent_jobs || [])]).map((item) => ({ item, generation: false })),
  ].sort((a, b) => active(b.item) - active(a.item) || (b.item.created_at || "").localeCompare(a.item.created_at || "")).slice(0, 8);
}

function overviewJobRow({ item, generation }) {
  const live = ["queued", "running", "pausing", "paused"].includes(item.status);
  const prefix = generation ? "data-clean-" : "data-";
  const canPause = item.status === "running" || item.status === "queued";
  return `
    <div class="list-row" ${prefix}job="${item.id}">
      <span class="ds-type">${generation ? "生成" : "标注"}</span>
      <div class="list-main">
        <b>${esc(item.name)}</b>
        <span>${esc(item.dataset_name || "")} · ${dsNumber(item.done)} / ${dsNumber(item.total)}${failText(item.failed || item.fail_count)}${!generation && item.status === "done" && item.same_rate != null ? ` · 一致率 ${item.same_rate || 0}%` : ""}</span>
        ${live ? `<div class="progress run"><span style="width:${item.total ? Math.round((item.done || 0) * 100 / item.total) : 0}%"></span></div>` : ""}
      </div>
      <div class="list-side">
        <span class="muted list-time">${esc(item.created_at || "")}</span>
        ${statusPill(item.status)}
        ${canPause ? `<div class="row-actions"><button class="ghost" ${prefix}pause="${item.id}">暂停</button></div>` : ""}
        ${item.status === "paused" ? `<div class="row-actions"><button class="ghost" ${prefix}resume="${item.id}">继续</button></div>` : ""}
        <span class="chevron">›</span>
      </div>
    </div>`;
}

let nextOverviewPoll = 0;
async function renderOverview(seq) {
  const data = await api("/api/overview?view=dashboard");
  if (seq !== renderSeq) return;
  const latest = data.latest_stats || {};
  const todos = overviewTodos(data);
  const missing = data.missing || [];
  const jobs = overviewJobs(data);
  const pending = todos.open.length || missing.length;
  const clearNames = todos.clear.map((item) => item.title).join("、");
  $("top-actions").innerHTML = `<button class="primary" id="o-import">导入数据</button>`;
  $("o-import").onclick = openImport;
  const previousQueue = $("queue-panel");
  $("overview").innerHTML = `
    ${data.snapshot_error ? '<div class="muted">统计刷新失败，正在重试</div>' : ""}
    ${data.snapshot_pending ? '<div class="muted">正在汇总待办，任务进度可实时查看…</div>' : `
    <div class="muted">待办统计更新于 ${data.snapshot_age || 0} 秒前${data.refreshing ? "，刷新中" : ""}</div>
    ${pending ? `
      <div class="group-title">需要处理</div>
      <div class="group">
        <div class="list">
          ${missing.map((item) => `
            <button type="button" class="list-row" data-go="${item.page === "samples" ? "cleanData" : item.page}">
              <div class="list-main"><b>${esc(item.text)}</b><span>开始使用前需要先完成</span></div>
              <div class="list-side"><span class="chevron">›</span></div>
            </button>`).join("")}
          ${todos.open.map((item) => `
            <button type="button" class="list-row" ${item.attrs}>
              <div class="list-main"><b>${item.title}</b><span>${item.sub}</span></div>
              <div class="list-side"><span class="count ${item.bad ? "bad-text" : ""}">${dsNumber(item.count)}</span><span class="chevron">›</span></div>
            </button>`).join("")}
        </div>
        ${clearNames ? `<div class="zero-line">没有待办：${clearNames}</div>` : ""}
      </div>` : `
      <div class="group all-clear">
        <span class="ds-node" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="m3.5 8 3 3 6-6"/></svg></span>
        <div><b>当前没有需要处理的事项</b><span>${clearNames}都已清零</span></div>
      </div>`}`}
    <div class="metric-strip">
      ${metric("数据集", data.datasets || 0)}
      ${metric("样本", data.samples || 0)}
      ${metric("生成任务", data.clean_jobs || 0, { sub: data.clean_running ? `${data.clean_running} 个未结束` : "" })}
      ${metric("打标任务", data.jobs || 0, { sub: data.running ? `${data.running} 个未结束` : data.latest_job_id && latest.comparable ? `最近一致率 ${latest.same_rate || 0}%` : "" })}
    </div>
    <div class="section-head">
      <div class="group-title">最近任务</div>
      <div><button class="ds-link" data-go="cleanJobs">生成任务 ›</button> <button class="ds-link" data-go="jobs">打标任务 ›</button></div>
    </div>
    <div class="group">
      ${jobs.length ? `<div class="list">${jobs.map(overviewJobRow).join("")}</div>` : `<div class="empty">还没有生成或打标任务。</div>`}
    </div>
    <div class="panel" id="queue-panel" hidden></div>`;
  nextOverviewPoll = Date.now() + (data.refreshing ? 2000 : jobs.some(({item}) => jobIsLive(item)) ? 5000 : 30000);
  if (previousQueue?.dataset.expanded) {
    $("queue-panel").replaceWith(previousQueue);
  } else if (data.queues?.[state.queueView.queue || "review"]?.count) {
    const panel = $("queue-panel");
    panel.hidden = false;
    panel.innerHTML = '<button class="ghost">查看跨任务待处理</button>';
    panel.firstChild.onclick = async () => {
      panel.dataset.expanded = "1";
      panel.firstChild.disabled = true;
      try { await renderQueuePanel(); }
      catch (err) { delete panel.dataset.expanded; toast(err.message); }
      finally { if (panel.firstChild) panel.firstChild.disabled = false; }
    };
  }
  $("overview").querySelectorAll("[data-job]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("button")) return;
    openJobQueue(row.dataset.job);
  });
  $("overview").querySelectorAll("[data-open-review-queue]").forEach((card) => card.onclick = () => {
    const queue = card.dataset.openReviewQueue || "review";
    const source = queue === "review" ? data.queues.review : data.queues[queue];
    if (source && source.job_id) openJobQueue(source.job_id, queue === "review" ? "" : queue);
    else {
      state.jobsView = "work";
      state.jobFilter = { status: "", changed: "", label: "", stage: "", q: "", queue: queue === "review" ? "" : queue, offset: 0 };
      setPage("jobs");
    }
  });
  $("overview").querySelectorAll("[data-pause]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.pause}/pause`, { method: "POST" });
    toast("已请求暂停");
    render();
  });
  $("overview").querySelectorAll("[data-resume]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.resume}/resume`, { method: "POST" });
    toast("任务已继续");
    render();
  });
  $("overview").querySelectorAll("[data-clean-job]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("button")) return;
    openCleanJob(row.dataset.cleanJob);
  });
  $("overview").querySelectorAll("[data-open-clean-job]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openCleanJob(btn.dataset.openCleanJob);
  });
  $("overview").querySelectorAll("[data-clean-pause]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.cleanPause}/pause`, { method: "POST" });
    toast("已请求暂停");
    render();
  });
  $("overview").querySelectorAll("[data-clean-resume]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.cleanResume}/resume`, { method: "POST" });
    toast("任务已继续");
    render();
  });
  bindGo($("overview"));
  bindGo($("top-actions"));
  bindScanJumps($("overview"));
}

function modelForm(model = {}) {
  return `
    <div class="panel">
      <h3>${model.id ? "编辑模型" : "新增模型"}</h3>
      <div class="form-grid">
        <label>名称<input id="m-name" value="${esc(model.name || "")}"></label>
        <label>接口地址<input id="m-url" size="42" value="${esc(model.base_url || "")}"></label>
        <label>模型名<input id="m-model" value="${esc(model.model_id || "")}"></label>
        <label>API Key<input id="m-key" type="password" placeholder="${model.api_key_set ? "已保存，留空则不改" : "本地模型可留空"}"></label>
      </div>
      <label>额外请求字段 JSON<textarea id="m-extra" style="min-height:90px">${esc(model.extra_json || "{}")}</textarea></label>
      <p class="form-hint">温度、max_tokens 和思考在创建打标任务或生成任务时设置。</p>
      <div class="toolbar" style="margin-top:12px">
        <button class="primary" id="m-save">${model.id ? "保存修改" : "新增模型"}</button>
        ${model.id ? `<button class="ghost" id="m-cancel">取消编辑</button>` : ""}
      </div>
    </div>`;
}

async function renderModels(seq) {
  state.models = await api("/api/models");
  if (seq !== renderSeq) return;
  const editing = state.models.find((item) => item.id === state.editingModel) || {};
  const showForm = state.modelFormOpen || Boolean(editing.id);
  $("top-actions").innerHTML = showForm
    ? `<button class="ghost" id="m-back">返回模型列表</button>`
    : `<button class="primary" id="m-add">新增模型</button>`;
  $("models").innerHTML = `
    <p class="lead">生成和打标都使用这里的模型。密钥只保存在本地。</p>
    ${showForm ? modelForm(editing) : `
    <div class="model-grid">
      ${state.models.map((item) => `
        <div class="card model-card">
          <h3>${esc(item.name)}</h3>
          <div class="muted">${esc(item.model_id)}</div>
          <div class="clip" style="margin:8px 0">${esc(item.base_url)}</div>
          <div>${item.api_key_set ? `<span class="pill ok">密钥已保存</span>` : `<span class="pill warn">未设置密钥</span>`}</div>
          <div class="toolbar" style="margin-top:12px">
            <button class="ghost" data-edit="${item.id}">编辑</button>
            <button class="ghost" data-test="${item.id}">测试连通</button>
            <button class="danger" data-del="${item.id}">删除</button>
          </div>
        </div>`).join("") || `<div class="empty">还没有模型。先新增一个 OpenAI 兼容接口。</div>`}
    </div>`}`;
  if ($("m-add")) $("m-add").onclick = () => { state.modelFormOpen = true; state.editingModel = null; render(); };
  if ($("m-back")) $("m-back").onclick = () => { state.modelFormOpen = false; state.editingModel = null; render(); };
  if ($("m-save")) $("m-save").onclick = async () => {
    const payload = {
      name: $("m-name").value.trim(),
      base_url: $("m-url").value.trim(),
      model_id: $("m-model").value.trim(),
      api_key: $("m-key").value,
      extra_json: $("m-extra").value || "{}",
      enabled: true,
    };
    if (!payload.name || !payload.base_url || !payload.model_id) return toast("请填写名称、地址和模型名");
    try {
      JSON.parse(payload.extra_json);
    } catch {
      return toast("额外请求字段不是合法 JSON");
    }
    try {
      if (editing.id) {
        await api(`/api/models/${editing.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      } else {
        await api("/api/models", jsonBody(payload));
      }
    } catch (error) {
      return toast(error.message);
    }
    state.editingModel = null;
    state.modelFormOpen = false;
    toast("模型已保存");
    render();
  };
  if ($("m-cancel")) $("m-cancel").onclick = () => { state.editingModel = null; state.modelFormOpen = false; render(); };
  $("models").querySelectorAll("[data-edit]").forEach((btn) => btn.onclick = () => {
    state.editingModel = Number(btn.dataset.edit);
    state.modelFormOpen = true;
    render();
  });
  $("models").querySelectorAll("[data-test]").forEach((btn) => btn.onclick = async () => {
    btn.disabled = true;
    btn.textContent = "测试中";
    try {
      const result = await api(`/api/models/${btn.dataset.test}/test`, { method: "POST" });
      toast(`测试成功：${result.reply || "ok"}`);
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连通";
    }
  });
  $("models").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = async () => {
    if (!await confirmBox("删除模型", "删除后，已完成任务仍会保留，但不能再用这个模型新建任务。")) return;
    await api(`/api/models/${btn.dataset.del}`, { method: "DELETE" });
    render();
  });
}

async function renderPrompts(seq) {
  const all = await api("/api/prompts");
  if (seq !== renderSeq) return;
  const list = all.filter((item) => item.dimension === state.promptDimension && item.stage === state.promptStage);
  const active = list.find((item) => item.active) || list[0];
  const currentId = state.promptId || (active && active.id);
  const detail = currentId ? await api(`/api/prompts/${currentId}`) : { content: "", version: "", note: "" };
  if (seq !== renderSeq) return;
  $("top-actions").innerHTML = `
    <button class="ghost" id="p-reimport">同步 prompt 目录</button>
    <a class="btn" href="/api/prompts/export?dimension=${state.promptDimension}&stage=${state.promptStage}">导出当前版本</a>`;
  $("prompts").innerHTML = `
    <p class="lead">先选维度和阶段，再查看或保存版本。当前默认版本是 V1.0，不可删除。保存会生成新版本并立即启用，历史任务仍使用当时冻结的提示词。</p>
    <label class="dim-select">维度
      <select id="p-dim">${state.dimensions.map((item) => `<option value="${item.code}" ${item.code === state.promptDimension ? "selected" : ""}>${item.code} ${esc(item.name)}</option>`).join("")}</select>
    </label>
    <div class="split">
      <div class="panel dim-panel">
        <h3>维度</h3>
        <div class="dim-list">
          ${state.dimensions.map((item) => {
            const versions = all.filter((row) => row.dimension === item.code && row.active);
            const same = versions.length === 3 && versions.every((row) => row.version === versions[0].version);
            return `<button class="dim-item ${item.code === state.promptDimension ? "active" : ""}" data-dim="${item.code}">
              <b>${item.code} ${esc(item.name)}</b>
              <div class="muted">${same ? esc(versions[0].version) : versions.map((row) => `${STAGE_TEXT[row.stage] || row.stage} ${esc(row.version)}`).join(" · ") || "未配置"}</div>
            </button>`;
          }).join("")}
        </div>
      </div>
      <div>
        <div class="stage-tabs">
          ${["input", "output", "qr"].map((stage) => `<button data-stage="${stage}" class="${state.promptStage === stage ? "active" : ""}">${STAGE_TEXT[stage]}</button>`).join("")}
        </div>
        <div class="panel">
          <div class="toolbar">
            <label>新版本号<input id="p-ver" value="${esc((detail.version || "V1.0") + "-edit")}"></label>
            <label>说明<input id="p-note" placeholder="这次改了什么"></label>
            <span class="muted" id="p-meta">${(detail.content || "").length} 字 · ${detail.is_default ? "默认版本" : detail.active ? "当前启用" : "历史版本"}</span>
          </div>
          <textarea id="p-content">${esc(detail.content || "")}</textarea>
          <div class="toolbar" style="margin-top:12px">
            <button class="primary" id="p-save">保存为新版本并启用</button>
          </div>
        </div>
        <div class="panel" style="margin-top:14px">
          <h3>版本历史</h3>
          <div class="table-wrap">
            <table>
              <thead><tr><th>版本</th><th>说明</th><th>状态</th><th></th></tr></thead>
              <tbody>
                ${list.map((item) => `
                  <tr>
                    <td>${esc(item.version)}<div class="muted">${esc(item.created_at)}</div></td>
                    <td>${esc(item.note || "无")}</td>
                    <td>${item.is_default ? `<span class="pill">默认 V1.0</span>` : item.active ? statusPill("done") : `<span class="pill">历史</span>`}</td>
                    <td>
                      <div class="row-actions">
                        <button class="ghost" data-open="${item.id}">查看</button>
                        ${item.active ? "" : `<button class="ghost" data-act="${item.id}">启用</button>`}
                        ${item.is_default ? "" : `<button class="danger" data-del="${item.id}">删除</button>`}
                      </div>
                    </td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>`;
  const pickDimension = (code) => {
    state.promptDimension = code;
    state.promptId = null;
    render();
  };
  $("p-dim").onchange = () => pickDimension($("p-dim").value);
  $("prompts").querySelectorAll("[data-dim]").forEach((btn) => btn.onclick = () => pickDimension(btn.dataset.dim));
  $("prompts").querySelectorAll("[data-stage]").forEach((btn) => btn.onclick = () => {
    state.promptStage = btn.dataset.stage;
    state.promptId = null;
    render();
  });
  $("p-content").oninput = () => {
    $("p-meta").textContent = `${$("p-content").value.length} 字 · 未保存`;
  };
  $("p-reimport").onclick = async () => {
    if (!await confirmBox("同步提示词", "如果磁盘上的提示词和当前启用版本不同，会生成新版本并启用。")) return;
    const result = await api("/api/prompts/reimport", { method: "POST" });
    toast(`已同步 ${result.created} 个提示词`);
    render();
  };
  $("p-save").onclick = async () => {
    if (!$("p-content").value.trim()) return toast("提示词不能为空");
    await api("/api/prompts", jsonBody({
      dimension: state.promptDimension,
      stage: state.promptStage,
      version: $("p-ver").value.trim() || "v-edit",
      note: $("p-note").value.trim(),
      content: $("p-content").value,
    }));
    state.promptId = null;
    toast("已保存并启用新版本");
    render();
  };
  $("prompts").querySelectorAll("[data-open]").forEach((btn) => btn.onclick = () => {
    state.promptId = Number(btn.dataset.open);
    render();
  });
  $("prompts").querySelectorAll("[data-act]").forEach((btn) => btn.onclick = async () => {
    await api(`/api/prompts/${btn.dataset.act}/activate`, { method: "POST" });
    state.promptId = Number(btn.dataset.act);
    toast("已切换启用版本");
    render();
  });
  $("prompts").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = async () => {
    if (!await confirmBox("删除提示词版本", "默认版本 V1.0 会保留。删除后不能再启用这个版本。")) return;
    await api(`/api/prompts/${btn.dataset.del}`, { method: "DELETE" });
    if (String(state.promptId) === btn.dataset.del) state.promptId = null;
    toast("已删除该版本");
    render();
  });
}

async function renderLabels(seq) {
  state.labelSets = await api("/api/label-sets");
  if (seq !== renderSeq) return;
  const viewing = state.labelSets.find((item) => item.active) || state.labelSets[0];
  const rules = viewing ? JSON.parse(viewing.rules_json) : {};
  $("top-actions").innerHTML = "";
  $("labels").innerHTML = `
    <p class="lead">只保留一个默认标签集。勾选每个维度允许的等级，保存后立即用于新任务。</p>
    <div class="panel">
      <div class="form-grid">
        <label>名称<input id="l-name" value="${esc(viewing ? viewing.name : "默认标签集")}"></label>
        <label>版本<input id="l-ver" value="${esc(viewing ? viewing.version : "V1.0")}" disabled></label>
        <label>说明<input id="l-note" value="${esc(viewing ? viewing.note || "" : "")}"></label>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>维度</th><th>允许标签</th></tr></thead>
          <tbody>
            ${state.dimensions.map((item) => {
              const current = rules[item.code] || item.labels;
              return `<tr>
                <td>${item.code} ${item.name}</td>
                <td><div class="chips">${LABEL_CHOICES.map((label) => `
                  <button type="button" class="chip ${current.includes(label) ? "on" : ""}" data-dim="${item.code}" data-label="${label}">${label}</button>
                `).join("")}</div></td>
              </tr>`;
            }).join("")}
          </tbody>
        </table>
      </div>
      <div class="toolbar" style="margin-top:12px"><button class="primary" id="l-save">保存默认标签</button></div>
    </div>`;
  $("labels").querySelectorAll(".chip").forEach((btn) => btn.onclick = () => btn.classList.toggle("on"));
  $("l-save").onclick = async () => {
    const next = {};
    state.dimensions.forEach((item) => {
      next[item.code] = [...$("labels").querySelectorAll(`.chip.on[data-dim="${item.code}"]`)].map((chip) => chip.dataset.label);
    });
    if (Object.values(next).some((labels) => !labels.length)) return toast("每个维度至少保留一个标签");
    await api("/api/label-sets", jsonBody({
      name: $("l-name").value.trim() || "默认标签集",
      note: $("l-note").value.trim(),
      rules: next,
    }));
    toast("已保存默认标签");
    render();
  };
}

async function waitImport(importId) {
  while (true) {
    const status = await api(`/api/samples/import-status?id=${importId}`);
    const total = status.total || 0;
    const processed = status.processed || 0;
    const pct = total ? Math.min(100, Math.round(processed * 100 / total)) : 0;
    setBusy(total ? `正在导入 ${processed} / ${total}（${pct}%）` : `正在导入，已处理 ${processed} 条`);
    if (status.status === "done") return status.result;
    if (status.status === "failed") throw new Error(status.error || "导入失败");
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
}

function sampleQuery(view = "page") {
  const query = new URLSearchParams({ limit: "20", view });
  if (view === "page") {
    if (state.sampleFilter.before) query.set("before_id", state.sampleFilter.before);
    if (state.sampleFilter.after) query.set("after_id", state.sampleFilter.after);
  }
  if (state.sampleFilter.dataset) query.set("dataset_id", state.sampleFilter.dataset);
  if (state.sampleFilter.dimension) query.set("dimension", state.sampleFilter.dimension);
  if (state.sampleFilter.label) query.set("label", state.sampleFilter.label);
  if (state.sampleFilter.stale) query.set("stale", "1");
  if (state.sampleFilter.q) query.set("q", state.sampleFilter.q);
  return query;
}

function openDatasetCheck() {
  const options = state.datasets.map(d => `<option value="${d.id}">${esc(d.name)} (#${d.id})</option>`).join("");
  openDrawer("重叠与冲突检测", `
    <label>训练集<select id="check-train">${options}</select></label>
    <label>测试集<select id="check-test"><option value="">只检查训练集</option>${options}</select></label>
    <p>合并连续空白后，按输入和完整问答分别检查跨集重叠。同维度、同阶段检查有效原标签与当前正文金标。每类最多展示 50 组样本 ID。</p>
    <button id="check-run">开始检测</button><div id="check-report"></div>`);
  if (state.sampleFilter.dataset) $("check-train").value = state.sampleFilter.dataset;
  const run = $("check-run"), report = $("check-report");
  run.onclick = async () => {
    run.disabled = true;
    report.textContent = "正在检测…";
    const test = $("check-test").value, train = $("check-train").value;
    $("check-test").disabled = $("check-train").disabled = true;
    try {
      const data = await api(`/api/samples/check?train=${$("check-train").value}&test=${test}`);
      const {overlap, conflict} = data.totals;
      report.innerHTML = `
        ${test ? `<p>跨集重叠 · 输入 ${overlap.input || 0} 组，问答 ${overlap.qr || 0} 组</p>` : ""}
        <p>标签冲突 · 输入 ${conflict.input || 0} 组，输出 ${conflict.output || 0} 组，问答 ${conflict.qr || 0} 组</p>
        ${test ? `<a class="btn ghost" href="/api/samples/deduplicated?train=${train}&test=${test}">导出去重训练集</a>
          <p class="muted">排除与测试集输入和输出均相同的样本，以及两侧全空样本。忽略连续空白差异，保留同输入不同回答的记录。</p>` : ""}
        ${qualityReport(data.profile)}
        ${data.examples.map(r => `<p>${r.kind === "overlap" ? "重叠" : "冲突"} · ${esc(r.stage)} ${esc(r.dimension)} · #${r.first_id} / #${r.second_id} ${esc((r.labels || []).join(" / "))}</p>`).join("")}`;
    } catch (error) {
      report.textContent = error.message;
    } finally {
      run.disabled = false;
      if ($("check-test")) $("check-test").disabled = $("check-train").disabled = false;
    }
  };
}

let filteredCount;

function updateSampleCount(seq, samples) {
  const show = total => {
    if (seq !== renderSeq || !$("sample-count")) return;
    $("sample-count").textContent = total == null ? "总数暂不可用" : dsNumber(total) + " 条";
    if ($("sample-pages") && total != null) {
      $("sample-pages").textContent = " / " + dsNumber(Math.max(1, Math.ceil(total / 20)));
    }
  };
  if (samples.total != null) return show(samples.total);
  const url = "/api/samples?" + sampleQuery("count");
  if (!filteredCount || filteredCount.url !== url || Date.now() >= filteredCount.expires) {
    const request = api(url).then(data => data.total).catch(() => null);
    filteredCount = { url, request, expires: Date.now() + 15000 };
  }
  filteredCount.request.then(show);
}

async function renderSamples(seq) {
  const [datasets, samples] = await Promise.all([api("/api/datasets"), api(`/api/samples?${sampleQuery()}`)]);
  if (seq !== renderSeq) return;
  if (!samples.items.length && state.sampleFilter.offset > 0) {
    Object.assign(state.sampleFilter, { offset: 0, before: null, after: null });
    return renderSamples(seq);
  }
  state.datasets = datasets;
  $("top-actions").innerHTML = `
    <button class="ghost" id="s-versions">样本版本</button>
    <button class="ghost" id="s-check">重叠与冲突检测</button>
    <button class="ghost" id="s-manage">管理数据集</button>
    <a class="btn" href="/api/samples/export${state.sampleFilter.dataset ? `?dataset_id=${state.sampleFilter.dataset}` : ""}">${state.sampleFilter.dataset ? "导出所选数据集" : "导出全部样本"}</a>`;
  const { offset } = state.sampleFilter;
  $("samples").innerHTML = `
    <div class="panel">
      <div class="filter-bar">
        <label>数据集
          <select id="s-dataset">
            <option value="">全部</option>
            ${state.datasets.map((item) => `<option value="${item.id}" ${String(item.id) === String(state.sampleFilter.dataset) ? "selected" : ""}>${esc(item.name)}（${dsNumber(item.sample_count)}）</option>`).join("")}
          </select>
        </label>
        <label>维度<select id="s-filter-dim">${dimOptions(state.sampleFilter.dimension)}</select></label>
        <label>原标签
          <select id="s-label">
            <option value="">全部标签</option>
            ${LABEL_CHOICES.map((label) => `<option value="${label}" ${state.sampleFilter.label === label ? "selected" : ""}>${label}</option>`).join("")}
          </select>
        </label>
        <label>标签状态
          <select id="s-stale"><option value="">全部</option><option value="1" ${state.sampleFilter.stale ? "selected" : ""}>待复核</option></select>
        </label>
        <label>搜索<input id="s-q" type="search" value="${esc(state.sampleFilter.q)}" placeholder="编号或正文，按回车搜索"></label>
      </div>
      <div class="section-head"><h3>样本 · <span id="sample-count">正在统计…</span></h3></div>
      ${samples.items.length ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>编号</th><th>维度</th><th>输入</th><th>输出</th><th>原输入标签</th><th>原输出标签</th><th>原联合标签</th></tr></thead>
            <tbody>
              ${samples.items.map((item) => `
                <tr class="clickable" data-sample="${item.id}">
                  <td>${esc(item.sample_key || item.id)}</td>
                  <td>${esc(item.dimension)}</td>
                  <td class="clip">${esc(item.prompt)}</td>
                  <td class="clip">${esc(item.response)}</td>
                  <td>${originalLabel(item.input_label, item.input_label_stale)}</td>
                  <td>${originalLabel(item.output_label, item.output_label_stale)}</td>
                  <td>${originalLabel(item.joint_label, item.joint_label_stale)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
        <div class="pager">
          <span class="muted">第 ${dsNumber(offset / 20 + 1)}<span id="sample-pages"></span> 页</span>
          <div class="toolbar">
            <button class="ghost" id="s-prev" ${!samples.has_previous ? "disabled" : ""}>上一页</button>
            <button class="ghost" id="s-next" ${!samples.has_next ? "disabled" : ""}>下一页</button>
          </div>
        </div>` : `<div class="empty">没有符合条件的样本。</div>`}
    </div>`;
  const applyFilter = () => {
    state.sampleFilter = {
      dataset: $("s-dataset").value,
      dimension: $("s-filter-dim").value,
      label: $("s-label").value,
      stale: $("s-stale").value,
      q: $("s-q").value.trim(),
      offset: 0,
    };
    render();
  };
  ["s-dataset", "s-filter-dim", "s-label", "s-stale", "s-q"].forEach((id) => { $(id).onchange = applyFilter; });
  $("s-versions").onclick = openVersions;
  $("s-check").onclick = openDatasetCheck;
  $("s-manage").onclick = () => openDatasetManager().catch((err) => toast(err.message));
  updateSampleCount(seq, samples);
  function movePage(back) {
    Object.assign(state.sampleFilter, {
      offset: Math.max(0, offset + (back ? -20 : 20)),
      before: back ? null : samples.items.at(-1).id,
      after: back ? samples.items[0].id : null,
    });
    render();
  }
  if ($("s-prev")) $("s-prev").onclick = () => movePage(true);
  if ($("s-next")) $("s-next").onclick = () => movePage(false);
  $("samples").querySelectorAll("[data-sample]").forEach((row) => row.onclick = async () => {
    const item = await api(`/api/samples/${row.dataset.sample}`);
    openDrawer(item.sample_key || `样本 ${item.id}`, `
      <div>${originalLabel(item.input_label, item.input_label_stale)} ${originalLabel(item.output_label, item.output_label_stale)} ${originalLabel(item.joint_label, item.joint_label_stale)} <span class="pill">${esc(dimName(item.dimension))}</span></div>
      <div class="muted">原输入标签 / 原输出标签 / 原联合标签</div>
      <div class="side-head"><h3>输入</h3>${item.prompt_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.prompt || "无")}</div>
      <div class="side-head"><h3>输出</h3>${item.response_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.response || "无")}</div>
      <h3>样本来源</h3>
      <div>数据集 #${item.dataset_id} · 样本 #${item.id} · 正文 V${item.text_version}</div>
      <div class="muted">${esc(item.source || "未填写来源")} · ${esc(item.created_at)}</div>
      ${item.source_clean_record_id ? `<p>原始记录 #${item.source_clean_record_id}</p>` : ""}
      ${item.gen_kind ? `<p>生成部分 ${esc(item.gen_kind)} · ${esc(item.gen_model_name || "未知模型")}</p>` : ""}`);
  });
}

async function openDatasetManager() {
  const [datasets, deleted] = await Promise.all([api("/api/datasets"), api("/api/datasets/deleted")]);
  const row = (item, time, action) => `
    <div class="manage-row">
      <div><b>${esc(item.name)}</b><span>${dsNumber(item.sample_count)} 条 · ${esc(time)}</span></div>
      ${action}
    </div>`;
  openDrawer("管理数据集", `
    ${datasets.map((item) => row(item, `导入于 ${item.created_at}`, `<button class="danger" data-del="${item.id}">删除</button>`)).join("") || `<p class="muted">还没有数据集。</p>`}
    ${deleted.length ? `
      <h3>已隐藏</h3>
      <p class="muted">仍被历史任务或样本版本引用，样本没有删除，可以恢复。</p>
      ${deleted.map((item) => row(item, `隐藏于 ${item.deleted_at}`, `<button class="ghost" data-restore="${item.id}">恢复</button>`)).join("")}` : ""}
    <h3>备份</h3>
    <p class="muted">把整个数据库备份到服务器本地。</p>
    <button class="ghost" id="s-backup">备份数据库</button>`);
  const reload = async (text) => {
    filteredCount = null;
    Object.assign(state.sampleFilter, {offset:0, before:null, after:null});
    toast(text);
    render();
    await openDatasetManager();
  };
  const run = (btn, action) => async () => {
    btn.disabled = true;
    try {
      await action();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
    }
  };
  $("drawer-body").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = run(btn, async () => {
    if (!await confirmBox("删除数据集", "有关联任务或样本版本时仅隐藏数据集，其余情况将永久删除样本。")) return;
    const result = await api(`/api/datasets/${btn.dataset.del}`, { method: "DELETE" });
    if (String(state.sampleFilter.dataset) === btn.dataset.del) state.sampleFilter.dataset = "";
    await reload(result.soft ? "数据集已隐藏，历史任务仍可复核" : "数据集已删除");
  }));
  $("drawer-body").querySelectorAll("[data-restore]").forEach((btn) => btn.onclick = run(btn, async () => {
    await api(`/api/datasets/${btn.dataset.restore}/restore`, { method: "POST" });
    await reload("数据集已恢复");
  }));
  $("s-backup").onclick = run($("s-backup"), async () => {
    const result = await api("/api/backup");
    toast(`备份完成：${result.path}`);
  });
}

function jobQuery() {
  const query = new URLSearchParams({ limit: "30", offset: String(state.jobFilter.offset) });
  if (state.jobFilter.status) query.set("status", state.jobFilter.status);
  if (state.jobFilter.changed) query.set("changed", state.jobFilter.changed);
  if (state.jobFilter.label) query.set("label", state.jobFilter.label);
  if (state.jobFilter.stage) query.set("stage", state.jobFilter.stage);
  if (state.jobFilter.q) query.set("q", state.jobFilter.q);
  if (state.jobFilter.queue) query.set("queue", state.jobFilter.queue);
  return query;
}

function selectedDataset() {
  const id = state.jobForm.dataset || (state.datasets[0] && String(state.datasets[0].id)) || "";
  return state.datasets.find((item) => String(item.id) === String(id)) || null;
}

function scopedRows() {
  const rows = (state.jobStats && state.jobStats.dimensions) || [];
  return state.jobForm.dimension ? rows.filter((item) => item.dimension === state.jobForm.dimension) : rows;
}

const sumRows = (rows, key) => rows.reduce((sum, row) => sum + Number(row[key] || 0), 0);

function staleSampleCount() {
  const [mode] = state.jobModes;
  const single = state.jobModes.length === 1 && ["input", "output"].includes(mode);
  return sumRows(scopedRows(), single ? `stale_${mode}` : "stale_any");
}

function scopedSampleCount() {
  if (!state.jobStats) return selectedDataset() ? selectedDataset().sample_count : 0;
  return state.jobForm.runMode === "stale" ? staleSampleCount() : sumRows(scopedRows(), "n");
}

// 自动模式下两侧都有正文的样本要分别打输入、输出和联合，一条就是三次调用。
function estimateCalls(count, modelCount) {
  const rows = scopedRows();
  const total = sumRows(rows, "n");
  if (!total) return 0;
  const has = (mode) => state.jobModes.includes("auto") || state.jobModes.includes(mode);
  const both = sumRows(rows, "both_sides");
  const units = (has("input") ? both + sumRows(rows, "prompt_only") : 0)
    + (has("output") ? both + sumRows(rows, "response_only") : 0)
    + (has("qr") ? both : 0);
  return Math.round(units * count / total) * modelCount;
}

function summaryHtml({ label, count, note = "", rows, warn = "" }) {
  return `
    <div class="sum-head"><span>${label}</span><b class="${count ? "" : "ds-zero"}">${dsNumber(count)}<small>条</small></b></div>
    ${note ? `<p class="sum-note">${note}</p>` : ""}
    <dl class="sum-list">${rows.map(([key, value]) => `<div><dt>${key}</dt><dd>${value}</dd></div>`).join("")}</dl>
    ${warn ? `<p class="sum-warn">${warn}</p>` : ""}`;
}

function modelNames(ids) {
  return ids.map((id) => state.models.find((item) => String(item.id) === String(id))?.name).filter(Boolean).map(esc).join("、") || "未选择";
}

function paintJobSummary() {
  if (!$("j-sum")) return;
  const form = state.jobForm;
  const dataset = selectedDataset();
  const scoped = scopedSampleCount();
  const sample = form.runMode === "sample";
  const count = sample ? Math.min(Math.max(1, Number(form.sampleLimit) || 1), scoped) : scoped;
  const models = state.judgeMode ? state.jobModelIds : [form.model].filter(Boolean);
  const blocked = !dataset ? "还没有数据集，请先导入数据"
    : !scoped ? (form.runMode === "stale" ? "所选范围没有待复核样本" : "当前数据集在所选维度下没有样本")
      : !models.length ? "请先在设置里添加模型"
        : state.judgeMode && models.length < 2 ? "联合裁判至少选择两个模型" : "";
  $("j-sum").innerHTML = summaryHtml({
    label: sample ? "本次抽样试跑" : form.runMode === "stale" ? "本次待复核样本" : "本次全量打标",
    count,
    rows: [
      ["数据集", dataset ? esc(dataset.name) : "未选择"],
      ["维度", form.dimension ? esc(dimName(form.dimension)) : "全部维度"],
      ["模式", esc(modeText(state.jobModes))],
      ["模型", modelNames(models)],
      ["裁判", state.judgeMode ? "联合裁判" : "单模型"],
      ["模型调用", `约 ${dsNumber(estimateCalls(count, models.length))} 次`],
      ["参数", `温度 ${form.temperature} · ${form.maxTokens} tokens`],
      ["思考", form.thinking ? "开启" : "关闭"],
      ["并发", form.workers],
    ],
    warn: blocked || (dataset && dataset.needs_review_confirm ? "这个数据集还没有通过审核，开始前会再次确认。" : ""),
  });
  $("j-start").textContent = sample ? "开始抽样试跑" : form.runMode === "stale" ? "开始打标" : "开始全量打标";
  $("j-start").disabled = Boolean(blocked) || state.labelJobCreating;
}

function jobCreateHtml() {
  const form = state.jobForm;
  const chip = (on, attrs, text) => `<button type="button" class="chip ${on ? "on" : ""}" ${attrs}>${text}</button>`;
  return `
    <div class="create-layout">
      <div>
        <div class="form-section">
          <h4>任务与数据</h4>
          <div class="form-grid">
            <label>任务名<input id="j-name" value="${esc(form.name)}"></label>
            <label>数据集
              <select id="j-dataset">${state.datasets.map((item) => `<option value="${item.id}" ${String(item.id) === String(form.dataset) ? "selected" : ""}>${esc(item.name)}${item.needs_review_confirm ? " · 未审核" : ""}</option>`).join("")}</select>
            </label>
            <label>维度<select id="j-dim">${dimOptions(form.dimension)}</select></label>
          </div>
          <div class="chips" id="j-run-mode">
            ${chip(form.runMode === "full", 'data-run="full"', "全量打标")}
            ${chip(form.runMode === "sample", 'data-run="sample"', "抽样试跑")}
            ${chip(form.runMode === "stale", `data-run="stale" ${form.runMode !== "stale" && state.jobStats && !staleSampleCount() ? "disabled" : ""}`, `只打待复核样本${state.jobStats ? ` ${dsNumber(staleSampleCount())}` : ""}`)}
          </div>
          ${form.runMode === "stale" ? `<p class="form-hint">这些样本的正文已重新生成或改写，原标签可能不再适用。</p>` : ""}
          ${form.runMode === "sample" ? `
            <div class="form-grid" style="margin-top:14px">
              <label>试跑条数<input id="j-limit" type="number" min="1" value="${esc(form.sampleLimit)}"></label>
              <label>抽样方式
                <select id="j-sample-mode">
                  <option value="random" ${form.sampleMode === "random" ? "selected" : ""}>随机抽样</option>
                  <option value="head" ${form.sampleMode === "head" ? "selected" : ""}>按顺序取前 N 条</option>
                </select>
              </label>
            </div>
            <div class="chips">${[20, 50, 100, 200].map((n) => chip(Number(form.sampleLimit) === n, `data-limit="${n}"`, `${n} 条`)).join("")}</div>` : ""}
        </div>
        <div class="form-section">
          <h4>打标模式</h4>
          <div class="chips" id="j-modes">
            ${[["auto", "自动"], ["input", "输入打标"], ["output", "输出打标"], ["qr", "QR 打标"]].map(([mode, text]) => chip(state.jobModes.includes(mode), `data-mode="${mode}"`, text)).join("")}
          </div>
          <p class="form-hint">可多选。自动会按样本内容决定：只有一侧就打那一侧，两侧都有就把输入、输出、QR 都打标。其他模式在此之外追加。</p>
        </div>
        <div class="form-section">
          <h4>模型</h4>
          <div class="chips">
            ${chip(!state.judgeMode, 'data-judge="single"', "单模型")}
            ${chip(state.judgeMode, 'data-judge="joint"', "联合裁判")}
          </div>
          ${state.judgeMode ? `
            <div class="chips" id="j-models" style="margin-top:14px">${state.models.map((item) => chip(state.jobModelIds.includes(item.id), `data-model="${item.id}"`, esc(item.name))).join("")}</div>
            <p class="form-hint">所选模型同时打标，多数票作为结果。没有多数时记为冲突，保留各模型标签，等人工确认。</p>` : `
            <div class="form-grid" style="margin-top:14px">
              <label>模型<select id="j-model">${state.models.map((item) => `<option value="${item.id}" ${String(item.id) === String(form.model) ? "selected" : ""}>${esc(item.name)}</option>`).join("")}</select></label>
            </div>`}
        </div>
        <div class="form-section">
          <h4>调用参数</h4>
          <div class="form-grid">
            <label>温度<input id="j-temp" type="number" step="0.05" value="${esc(form.temperature)}"></label>
            <label>max_tokens<input id="j-tokens" type="number" min="16" value="${esc(form.maxTokens)}"></label>
            <label>并发<input id="j-workers" type="number" value="${esc(form.workers)}" min="1" max="16"></label>
          </div>
          <label class="check"><input type="checkbox" id="j-think" ${form.thinking ? "checked" : ""}>开启思考</label>
        </div>
      </div>
      <div class="panel create-side">
        <div id="j-sum"></div>
        <button class="primary" id="j-start"></button>
        <p class="form-hint">创建后会冻结当前启用的提示词和默认标签。</p>
      </div>
    </div>`;
}

function readJobForm() {
  if (!$("j-name")) return;
  state.jobForm = {
    name: $("j-name").value,
    dataset: $("j-dataset").value,
    model: $("j-model") ? $("j-model").value : state.jobForm.model,
    label: $("j-label") ? $("j-label").value : state.jobForm.label,
    workers: Number($("j-workers").value || 4),
    dimension: $("j-dim").value,
    runMode: state.jobForm.runMode,
    sampleLimit: $("j-limit") ? Number($("j-limit").value || 50) : state.jobForm.sampleLimit,
    sampleMode: $("j-sample-mode") ? $("j-sample-mode").value : state.jobForm.sampleMode,
    temperature: $("j-temp") ? Number($("j-temp").value || 0) : state.jobForm.temperature,
    maxTokens: $("j-tokens") ? Number($("j-tokens").value || 256) : state.jobForm.maxTokens,
    thinking: state.jobForm.thinking,
  };
}

async function refreshJobStats() {
  const dataset = selectedDataset();
  if (!dataset) {
    state.jobStats = null;
    return;
  }
  const stats = await api(`/api/datasets/${dataset.id}/stats`);
  if (selectedDataset()?.id === dataset.id) state.jobStats = { ...stats, dataset: String(dataset.id) };
}

const jobTabs = { overview: "进度", results: "标注明细", gold: "金标", prompts: "提示词" };
let jobTabSeq = 0;
const jobViewCache = { id: null, detail: null, stats: null, gold: null, meta: null };

function jobCanEdit(status) {
  return ["done", "paused", "cancelled", "failed"].includes(status);
}

function jobListHtml() {
  if (!state.jobs.length) return `<div class="panel"><div class="empty">还没有打标任务。</div></div>`;
  return `<div class="panel">
    <div class="table-wrap">
      <table>
        <thead><tr><th>任务</th><th>数据 / 模型</th><th>状态</th><th>进度</th><th></th></tr></thead>
        <tbody>
          ${state.jobs.map((item) => `
            <tr class="clickable ${item.id === state.jobId ? "active" : ""}" data-open="${item.id}">
              <td>${esc(item.name)}<div class="muted">${esc(item.created_at)} · ${esc(modeText(item.stage))}${item.sample_limit ? ` · 试跑 ${dsNumber(item.sample_limit)} 条` : ""}</div></td>
              <td>${esc(item.dataset_name || "")}<div class="muted">${esc(item.model_name || "")}${item.judge_mode === "joint" ? " · 联合裁判" : ""} · T ${item.temperature ?? 0} · max_tokens ${item.max_tokens ?? 256}${item.enable_thinking ? " · 思考开" : ""}</div></td>
              <td>${statusPill(item.status)}${item.note ? `<div class="muted">${esc(item.note)}</div>` : ""}</td>
              <td>
                ${dsNumber(item.done)} / ${dsNumber(item.total)}${failText(item.failed)}
                <div class="progress"><span style="width:${item.total ? Math.round(item.done * 100 / item.total) : 0}%"></span></div>
              </td>
              <td>
                <div class="row-actions">
                  <button class="ghost" data-export="${item.id}">导出</button>
                  ${item.status === "running" || item.status === "queued" ? `<button class="ghost" data-pause="${item.id}">暂停</button>` : ""}
                  ${item.status === "running" || item.status === "queued" || item.status === "pausing" ? `<button class="danger" data-cancel="${item.id}">停止</button>` : ""}
                  ${item.status === "paused" || item.status === "cancelled" || item.status === "failed" ? `<button class="ghost" data-resume="${item.id}">继续</button>` : ""}
                  ${item.failed && item.status !== "running" && item.status !== "pausing" ? `<button class="ghost" data-retry="${item.id}">重试失败</button>` : ""}
                  <button class="ghost" data-copy="${item.id}">复制重跑</button>
                  <button class="danger" data-del="${item.id}">删除</button>
                </div>
              </td>
            </tr>`).join("")}
        </tbody>
      </table>
    </div>
  </div>`;
}

function jobOverviewHtml(stats) {
  return `
    <div class="metric-strip cols-6">
      ${metric("成功", stats.ok || 0)}
      ${metric("改档", stats.changed || 0)}
      ${metric("冲突", stats.conflict || 0, { tone: "amber" })}
      ${metric("改派", stats.relabel || 0, { tone: "amber" })}
      ${metric("失败", stats.failed || 0, { tone: "bad" })}
      ${metric("人工修改", stats.manual || 0)}
    </div>
    <div class="metric-strip cols-3">
      ${metric("与原标签一致率", rateText(stats.same_rate, stats.comparable), { sub: `${stats.same || 0} / ${stats.comparable || 0} 条可比对，待复核标签不计` })}
      ${metric("模型一致率", rateText(stats.model_agree_rate, stats.model_compared), { sub: `${stats.model_agree || 0} / ${stats.model_compared || 0} 条可比对的联合结果` })}
      ${metric("人工与裁判一致率", rateText(stats.human_agree_rate, stats.human_compared), { sub: `${stats.human_same || 0} / ${stats.human_compared || 0} 条人工复核` })}
    </div>
    ${stats.relabel ? `<div class="panel"><h3>改派队列</h3><div class="muted">有 ${stats.relabel} 条样本维度不匹配，不算打标完成，也不能作为训练金标。请按建议维度确认改派后重跑。</div><div class="toolbar" style="margin-top:10px"><button class="ghost" id="r-relabel">查看改派队列</button></div></div>` : ""}`;
}

function jobPromptsHtml(job) {
  return `<div class="panel">
    <h3>本任务提示词版本</h3>
    <div class="muted">创建任务时冻结。改派样本会单独记录新维度提示词，不会改写这里的原始版本。调用参数：温度 ${job.temperature ?? 0}，max_tokens ${job.max_tokens ?? 256}，思考${job.enable_thinking ? "开启" : "关闭"}。</div>
    <div class="table-wrap" style="margin-top:10px">
      <table>
        <thead><tr><th>维度</th><th>阶段</th><th>版本</th><th>提示词 ID</th></tr></thead>
        <tbody>
          ${(job.prompt_versions || []).map((item) => `<tr><td>${esc(item.dimension)}</td><td>${esc(item.stage)}</td><td>${esc(item.version)}</td><td>${item.id}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">没有记录提示词版本</td></tr>`}
        </tbody>
      </table>
    </div>
  </div>`;
}

function jobResultsHtml(detail) {
  const editable = jobCanEdit(detail.job.status);
  return `<div class="panel">
    <h3>复核 · ${esc(detail.job.name)}</h3>
    <div class="toolbar">
      <label>结果
        <select id="r-changed">
          <option value="">全部</option>
          <option value="1" ${state.jobFilter.changed === "1" ? "selected" : ""}>只看改档</option>
          <option value="0" ${state.jobFilter.changed === "0" ? "selected" : ""}>只看一致</option>
        </select>
      </label>
      <label>状态
        <select id="r-status">
          <option value="">全部状态</option>
          <option value="ok" ${state.jobFilter.status === "ok" ? "selected" : ""}>成功</option>
          <option value="conflict" ${state.jobFilter.status === "conflict" ? "selected" : ""}>冲突</option>
          <option value="relabel" ${state.jobFilter.status === "relabel" ? "selected" : ""}>改派</option>
          <option value="failed" ${state.jobFilter.status === "failed" ? "selected" : ""}>失败</option>
        </select>
      </label>
      <label>新标签
        <select id="r-label">
          <option value="">全部标签</option>
          ${LABEL_CHOICES.map((label) => `<option value="${label}" ${state.jobFilter.label === label ? "selected" : ""}>${label}</option>`).join("")}
        </select>
      </label>
      <label>打标模式
        <select id="r-stage">
          <option value="">全部模式</option>
          <option value="input" ${state.jobFilter.stage === "input" ? "selected" : ""}>输入</option>
          <option value="output" ${state.jobFilter.stage === "output" ? "selected" : ""}>输出</option>
          <option value="qr" ${state.jobFilter.stage === "qr" ? "selected" : ""}>QR</option>
        </select>
      </label>
      <label>搜索<input id="r-q" value="${esc(state.jobFilter.q)}" placeholder="编号或正文"></label>
      <button class="ghost" id="r-search">筛选</button>
      <button class="ghost" id="r-refresh">刷新最新结果</button>
      <div class="chips">
        ${[
          ["", "全部队列"],
          ["conflict", "冲突"],
          ["dissent", "多数通过但有反对票"],
          ["jump", "L0/L3 对跳"],
          ["relabel", "改派"],
          ["failed", "失败"],
          ["manual", "已人工修改"],
        ].map(([value, text]) => `<button type="button" class="chip ${state.jobFilter.queue === value ? "on" : ""}" data-queue="${value}">${text}</button>`).join("")}
      </div>
      ${editable ? `<button class="ghost" id="r-review">${state.reviewMode ? "退出连续复核" : "连续复核"}</button>` : ""}
      ${editable ? `<button class="ghost" id="r-save-page">保存本页标签</button>` : ""}
    </div>
    ${editable ? "" : `<p class="muted">任务进行中，这里显示已经写出的结果。点开样本可以看原文和投票，改标签要等任务暂停或结束。</p>`}
    ${state.reviewMode && detail.results.length && editable ? reviewPanel(detail) : ""}
    ${detail.results.length ? `
      <div class="table-wrap">
        <table>
          <thead><tr><th>样本</th><th>维度</th><th>原输入</th><th>原输出</th><th>原联合</th><th>新输入</th><th>新输出</th><th>新联合</th><th>训练金标</th><th>文本</th><th></th></tr></thead>
          <tbody>
            ${detail.results.map((item) => `
              <tr class="clickable ${[item.input_status, item.output_status, item.joint_status].includes("conflict") ? "conflict" : ""} ${isRelabel(item) ? "relabel" : ""}" data-result="${item.sample_id}">
                <td>${esc(item.sample_key || item.sample_id)}</td>
                <td>${esc(item.dimension)}${item.suggested_dimension ? `<div class="muted">建议 ${esc(item.suggested_dimension)}</div>` : ""}</td>
                <td>${originalLabel(item.raw_input_label, item.input_label_stale)}</td>
                <td>${originalLabel(item.raw_output_label, item.output_label_stale)}</td>
                <td>${originalLabel(item.raw_joint_label, item.joint_label_stale)}</td>
                <td>${editable ? inlineLabelSelect(detail, item, "input", item.new_input_label, Boolean(item.prompt)) : stageResult(item.new_input_label, item.input_status, item.input_manual, item.input_votes)}</td>
                <td>${editable ? inlineLabelSelect(detail, item, "output", item.new_output_label, Boolean(item.response)) : stageResult(item.new_output_label, item.output_status, item.output_manual, item.output_votes)}</td>
                <td>${editable ? inlineLabelSelect(detail, item, "joint", item.new_joint_label, Boolean(item.prompt && item.response)) : stageResult(item.new_joint_label, item.joint_status, item.joint_manual, item.joint_votes)}</td>
                <td>${goldCell(item)}</td>
                <td class="clip">${esc(item.response || item.prompt)}</td>
                <td>
                  ${editable ? `<button class="ghost" data-save-row="${item.sample_id}">保存</button>` : ""}
                  <button class="ghost" data-manual="${item.sample_id}">详情</button>
                  ${editable && isRelabel(item) ? `<button class="ghost" data-reassign="${item.sample_id}">改派重跑</button>` : ""}
                </td>
              </tr>`).join("")}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span class="muted">筛选后 ${detail.total} 条</span>
        <div class="toolbar">
          <button class="ghost" id="r-prev" ${state.jobFilter.offset <= 0 ? "disabled" : ""}>上一页</button>
          <button class="ghost" id="r-next" ${state.jobFilter.offset + 30 >= detail.total ? "disabled" : ""}>下一页</button>
        </div>
      </div>` : `<div class="empty">没有符合条件的结果。</div>`}
  </div>`;
}

function bindJobList() {
  $("jobs").querySelectorAll("[data-export]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    exportJobGold(btn.dataset.export);
  });
  $("jobs").querySelectorAll("[data-open]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("a,button")) return;
    state.jobId = Number(row.dataset.open);
    state.jobFilter.offset = 0;
    jobViewCache.id = null;
    render();
  });
  $("jobs").querySelectorAll("[data-pause]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.pause}/pause`, { method: "POST" });
    toast("已请求暂停，正在等待当前样本完成");
    render();
  });
  $("jobs").querySelectorAll("[data-cancel]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.cancel}/cancel`, { method: "POST" });
    toast("已请求停止");
    render();
  });
  $("jobs").querySelectorAll("[data-resume]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.resume}/resume`, { method: "POST" });
    toast("任务已继续");
    render();
  });
  $("jobs").querySelectorAll("[data-retry]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.retry}/retry`, { method: "POST" });
    toast("已开始补测失败模型");
    render();
  });
  $("jobs").querySelectorAll("[data-copy]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    const preview = await api(`/api/jobs/${btn.dataset.copy}/copy-preview`);
    const versionText = (preview.prompt_versions || []).map((item) => `${item.dimension}/${item.stage} ${item.version}`).join("，");
    if (!await confirmBox("按当前启用提示词复制重跑", `将使用当前启用提示词：${versionText || "未找到启用提示词"}`)) return;
    const job = state.jobs.find((item) => String(item.id) === String(btn.dataset.copy));
    const dataset = state.datasets.find((item) => job && String(item.id) === String(job.dataset_id));
    if (dataset && dataset.needs_review_confirm) {
      if (!await confirmBox("数据尚未审核", "上传的数据未经过审核，是否进行打标？")) return;
    }
    const result = await api(`/api/jobs/${btn.dataset.copy}/copy`, jsonBody({ confirm_unreviewed: Boolean(dataset && dataset.needs_review_confirm) }));
    state.jobId = result.job_id;
    toast("已按当前启用提示词开始重跑");
    render();
  });
  $("jobs").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    if (!await confirmBox("删除任务", "会删除该任务及其全部打标结果，样本本身会保留。")) return;
    btn.disabled = true;
    setBusy("正在删除打标任务", 20, "正在清理任务结果，请稍候");
    try {
      await api(`/api/jobs/${btn.dataset.del}`, { method: "DELETE" });
      if (String(state.jobId) === btn.dataset.del) state.jobId = null;
      toast("任务已删除");
      await render();
    } catch (err) {
      toast(err.message);
    } finally {
      setBusy("");
    }
  });
}

function bindJobResults(detail) {
  if ($("r-search")) $("r-search").onclick = () => {
    state.jobFilter = {
      status: $("r-status").value,
      changed: $("r-changed").value,
      label: $("r-label").value,
      stage: $("r-stage").value,
      q: $("r-q").value.trim(),
      queue: state.jobFilter.queue,
      offset: 0,
    };
    jobViewCache.detail = null;
    render();
  };
  if ($("r-refresh")) $("r-refresh").onclick = () => {
    jobViewCache.detail = null;
    render();
  };
  $("jobs").querySelectorAll("[data-queue]").forEach((btn) => btn.onclick = () => {
    state.jobFilter = { ...state.jobFilter, queue: btn.dataset.queue, offset: 0 };
    state.reviewIndex = 0;
    jobViewCache.detail = null;
    render();
  });
  if ($("r-prev")) $("r-prev").onclick = () => { state.jobFilter.offset = Math.max(0, state.jobFilter.offset - 30); jobViewCache.detail = null; render(); };
  if ($("r-next")) $("r-next").onclick = () => { state.jobFilter.offset += 30; jobViewCache.detail = null; render(); };
  const openResult = (sampleId) => {
    const item = detail.results.find((entry) => String(entry.sample_id) === String(sampleId));
    if (!item) return;
    const canEdit = jobCanEdit(detail.job.status);
    const labelSet = state.labelSets.find((entry) => entry.id === detail.job.label_set_id)
      || state.labelSets.find((entry) => entry.active)
      || state.labelSets[0];
    const rules = JSON.parse(detail.job.rules_snapshot_json || labelSet?.rules_json || "{}");
    const allowed = rules[item.dimension] || LABEL_CHOICES;
    const selectHtml = (id, value, enabled) => `
      <select id="${id}" ${enabled ? "" : "disabled"}>
        <option value="">未标注</option>
        ${allowed.map((label) => `<option value="${label}" ${value === label ? "selected" : ""}>${label}</option>`).join("")}
      </select>`;
    openDrawer(item.sample_key || `结果 ${item.sample_id}`, `
      <div class="muted">${esc(dimName(item.dimension))}${item.sample_stage ? ` · 样本 ${esc(STAGE_TEXT[item.sample_stage] || item.sample_stage)}` : ""}</div>
      ${canEdit && isRelabel(item) ? `
        <h3>改派</h3>
        <div class="muted">当前样本维度不匹配，不算打标完成，也不能作为训练金标。确认后会同步修改样本库维度；若来自清洗数据集，也会回写清洗记录，再按新维度重跑。</div>
        ${item.suggested_dimension ? `<div class="muted">模型建议维度：${esc(dimName(item.suggested_dimension) || item.suggested_dimension)}</div>` : `<div class="muted">模型没有给出建议维度，请人工选择。</div>`}
        <div class="form-grid">
          <label>目标维度<select id="m-reassign">${state.dimensions.filter((entry) => entry.code !== item.dimension).map((entry) => `<option value="${entry.code}" ${entry.code === item.suggested_dimension ? "selected" : ""}>${entry.code} ${entry.name}</option>`).join("")}</select></label>
        </div>
        <div class="toolbar"><button class="primary" id="m-reassign-run">改派并重跑</button></div>
      ` : ""}
      <h3>原标签</h3>
      <div>输入 ${originalLabel(item.raw_input_label, item.input_label_stale)}　输出 ${originalLabel(item.raw_output_label, item.output_label_stale)}　联合 ${originalLabel(item.raw_joint_label, item.joint_label_stale)}</div>
      <h3>训练金标</h3>
      <div>输入 ${goldLabel(item.gold_input_label, item.input_status)}　输出 ${goldLabel(item.gold_output_label, item.output_status)}　联合 ${goldLabel(item.gold_joint_label, item.joint_status)}</div>
      <div class="muted">抽检达标并确认后，模型标签才成为金标，导出时写入“训练金标”列。人工改过的标签直接算金标。${item.text_outdated ? "这条样本打标后正文又更新过，需要重新打标。" : ""}</div>
      <h3>新标签</h3>
      ${canEdit ? `
        <div class="form-grid">
          <label>新输入标签${selectHtml("m-input", item.new_input_label || "", Boolean(item.prompt))}</label>
          <label>新输出标签${selectHtml("m-output", item.new_output_label || "", Boolean(item.response))}</label>
          <label>新联合标签${selectHtml("m-joint", item.new_joint_label || "", Boolean(item.prompt && item.response))}</label>
        </div>
        <div class="toolbar">
          <button class="primary" id="m-save">保存人工标签</button>
          <button class="ghost" id="m-undo">撤销上次修改</button>
        </div>
      ` : `
        <div>输入 ${labelPill(item.new_input_label)}　输出 ${labelPill(item.new_output_label)}　联合 ${labelPill(item.new_joint_label)}</div>
      `}
      <div class="side-head"><h3>输入</h3>${item.prompt_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.prompt || "无")}</div>
      <div class="side-head"><h3>输出</h3>${item.response_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.response || "无")}</div>
      <h3>输入打标原文</h3><div class="block">${esc(item.input_raw || item.input_error || "无")}</div>
      <h3>输出打标原文</h3><div class="block">${esc(item.output_raw || item.output_error || "无")}</div>
      <h3>联合打标原文</h3><div class="block">${esc(item.joint_raw || item.joint_error || "无")}</div>
      ${voteBlock("输入各模型与裁判", item.input_votes, item.new_input_label, item.input_status)}
      ${voteBlock("输出各模型与裁判", item.output_votes, item.new_output_label, item.output_status)}
      ${voteBlock("联合各模型与裁判", item.joint_votes, item.new_joint_label, item.joint_status)}
      <h3>修改历史</h3>
      <div class="block">${(detail.history || []).filter((entry) => String(entry.sample_id) === String(item.sample_id)).map((entry) => `${esc(entry.created_at)} · ${esc(entry.stage)}：${esc(entry.old_label || "空")} → ${esc(entry.new_label)}`).join("\n") || "还没有人工修改"}</div>`);
    if (canEdit && $("m-save")) {
      $("m-save").onclick = async () => {
        const saved = await saveSampleLabels(detail.job.id, item, {
          input: $("m-input").value,
          output: $("m-output").value,
          joint: $("m-joint").value,
        });
        toast(saved ? "已保存人工标签" : "没有改动");
        closeDrawer();
        render();
      };
    }
    if (canEdit && $("m-undo")) {
      $("m-undo").onclick = async () => {
        try {
          await api(`/api/jobs/${detail.job.id}/undo`, jsonBody({ sample_id: item.sample_id }));
        } catch (err) {
          return toast(err.message);
        }
        toast("已撤销上次人工修改");
        closeDrawer();
        render();
      };
    }
    if (canEdit && $("m-reassign-run")) {
      $("m-reassign-run").onclick = async () => {
        await api(`/api/jobs/${detail.job.id}/reassign`, jsonBody({
          sample_id: item.sample_id,
          dimension: $("m-reassign").value,
        }));
        toast("已改派并开始重跑");
        closeDrawer();
        render();
      };
    }
  };
  $("jobs").querySelectorAll("[data-result]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("button,select,input")) return;
    openResult(row.dataset.result);
  });
  $("jobs").querySelectorAll("[data-save-row]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    const item = detail.results.find((entry) => String(entry.sample_id) === String(btn.dataset.saveRow));
    const saved = item ? await saveSampleLabels(detail.job.id, item, rowLabels(btn.dataset.saveRow)) : false;
    toast(saved ? "本条标签已保存" : "没有改动");
    render();
  });
  if ($("r-save-page")) $("r-save-page").onclick = async () => {
    let changed = 0;
    for (const item of detail.results) {
      if (await saveSampleLabels(detail.job.id, item, rowLabels(item.sample_id))) changed += 1;
    }
    toast(changed ? `已保存 ${changed} 条改动` : "本页没有改动");
    render();
  };
  if ($("r-review")) $("r-review").onclick = () => {
    state.reviewMode = !state.reviewMode;
    state.reviewIndex = 0;
    render();
  };
  if ($("rv-prev")) $("rv-prev").onclick = () => {
    if (state.reviewIndex > 0) state.reviewIndex -= 1;
    else if (state.jobFilter.offset > 0) {
      state.jobFilter.offset = Math.max(0, state.jobFilter.offset - 30);
      state.reviewIndex = 29;
    }
    render();
  };
  if ($("rv-next")) $("rv-next").onclick = () => {
    if (state.reviewIndex + 1 < detail.results.length) state.reviewIndex += 1;
    else if (state.jobFilter.offset + detail.results.length < detail.total) {
      state.jobFilter.offset += 30;
      state.reviewIndex = 0;
    }
    render();
  };
  if ($("rv-save-next")) $("rv-save-next").onclick = async () => {
    const item = detail.results[state.reviewIndex];
    await saveSampleLabels(detail.job.id, item, {
      input: $("rv-input") ? $("rv-input").value : "",
      output: $("rv-output") ? $("rv-output").value : "",
      joint: $("rv-joint") ? $("rv-joint").value : "",
    });
    toast("已保存");
    render();
  };
  $("jobs").querySelectorAll("[data-manual]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openResult(btn.dataset.manual);
  });
  $("jobs").querySelectorAll("[data-reassign]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openResult(btn.dataset.reassign);
  });
}

async function loadJobTab(tab, seq) {
  const token = ++jobTabSeq;
  const live = () => seq === renderSeq && token === jobTabSeq && state.page === "jobs" && state.jobsView !== "create";
  const body = $("job-body");
  if (!body || !state.jobId) return;
  state.jobTab = Object.hasOwn(jobTabs, tab) ? tab : "results";
  $("jobs").querySelectorAll("[data-job-tab]").forEach((btn) => btn.setAttribute("aria-pressed", String(btn.dataset.jobTab === state.jobTab)));
  body.innerHTML = `<div class="panel empty" role="status">正在加载${jobTabs[state.jobTab]}…</div>`;
  try {
    if (state.jobTab === "overview") {
      const stats = jobViewCache.id === state.jobId && jobViewCache.stats
        ? jobViewCache.stats
        : await api(`/api/jobs/${state.jobId}/stats`);
      if (!live()) return;
      jobViewCache.id = state.jobId;
      jobViewCache.stats = stats;
      body.innerHTML = jobOverviewHtml(stats);
      if ($("r-relabel")) $("r-relabel").onclick = () => {
        state.jobTab = "results";
        state.jobFilter = { ...state.jobFilter, status: "relabel", offset: 0 };
        jobViewCache.detail = null;
        render();
      };
    } else if (state.jobTab === "results") {
      const detail = jobViewCache.id === state.jobId && jobViewCache.detail
        ? jobViewCache.detail
        : await api(`/api/jobs/${state.jobId}?${jobQuery()}&view=results`);
      if (!live()) return;
      if (state.reviewMode && state.reviewIndex >= detail.results.length) {
        state.reviewIndex = Math.max(0, detail.results.length - 1);
      }
      jobViewCache.id = state.jobId;
      jobViewCache.detail = detail;
      body.innerHTML = jobResultsHtml(detail);
      bindJobResults(detail);
    } else if (state.jobTab === "gold") {
      const selected = state.jobs.find((item) => item.id === state.jobId);
      const gold = jobViewCache.id === state.jobId && jobViewCache.gold
        ? jobViewCache.gold
        : await api(`/api/jobs/${state.jobId}/gold`);
      if (!live()) return;
      jobViewCache.id = state.jobId;
      jobViewCache.gold = gold;
      const readonly = !jobCanEdit(selected && selected.status);
      body.innerHTML = `<div class="panel" id="gold-panel">${goldPanelHtml(gold, { readonly })}</div>`;
      if (!readonly) bindGold({ job: { id: state.jobId } }, gold);
    } else {
      const meta = jobViewCache.id === state.jobId && jobViewCache.meta
        ? jobViewCache.meta
        : await api(`/api/jobs/${state.jobId}?view=meta`);
      if (!live()) return;
      jobViewCache.id = state.jobId;
      jobViewCache.meta = meta;
      body.innerHTML = jobPromptsHtml(meta.job);
    }
  } catch (err) {
    if (!live()) return;
    body.innerHTML = `<div class="panel" role="alert">${esc(err.message)} <button class="ghost" id="job-tab-retry">重试</button></div>`;
    if ($("job-tab-retry")) $("job-tab-retry").onclick = () => loadJobTab(state.jobTab, seq);
  }
}

async function renderJobWork(seq) {
  if (!state.jobId && state.jobs[0]) state.jobId = state.jobs[0].id;
  const selected = state.jobs.find((item) => item.id === state.jobId);
  const live = jobIsLive(selected);
  if (jobViewCache.id !== state.jobId) {
    jobViewCache.id = state.jobId;
    jobViewCache.detail = null;
    jobViewCache.stats = null;
    jobViewCache.gold = null;
    jobViewCache.meta = null;
  }
  $("page-title").textContent = PAGE_META.jobs[0];
  $("top-actions").innerHTML = `${selected ? `<button class="ghost" id="j-export">导出当前任务</button>` : ""}<button class="primary" id="j-new">新建任务</button>`;
  $("jobs").innerHTML = `
    ${jobListHtml()}
    ${selected ? `
      <div class="ds-meta" style="margin-top:14px">
        ${statusPill(selected.status)}
        <span>${esc(selected.name)}</span>
        <span id="job-live-count">${dsNumber(selected.done)} / ${dsNumber(selected.total)}${selected.failed ? `，失败 ${dsNumber(selected.failed)}` : ""}</span>
        <button class="ds-link" id="job-refresh">刷新</button>
      </div>
      ${live ? `<p class="muted" id="job-live-note">任务进行中，已完成 ${dsNumber(selected.done)} / ${dsNumber(selected.total)}${selected.failed ? `，失败 ${dsNumber(selected.failed)}` : ""}。下面可以查看已经写出的结果；改标签和确认金标要等任务暂停或结束。</p>
      <div class="progress run" style="margin:10px 0 0"><span style="width:${selected.total ? Math.round(selected.done * 100 / selected.total) : 0}%"></span></div>` : ""}
      <div class="ds-tabs" aria-label="打标任务视图">${Object.entries(jobTabs).map(([key, label]) =>
        `<button data-job-tab="${key}">${label}</button>`).join("")}</div>
      <div id="job-body"></div>` : ""}`;
  if ($("j-new")) $("j-new").onclick = () => { state.jobsView = "create"; render(); };
  if ($("j-export") && selected) $("j-export").onclick = () => exportJobGold(selected.id);
  if ($("job-refresh")) $("job-refresh").onclick = () => {
    jobViewCache.detail = null;
    jobViewCache.stats = null;
    jobViewCache.gold = null;
    jobViewCache.meta = null;
    render();
  };
  bindJobList();
  $("jobs").querySelectorAll("[data-job-tab]").forEach((btn) => btn.onclick = () => loadJobTab(btn.dataset.jobTab, seq));
  if (selected) await loadJobTab(state.jobTab, seq);
}

async function renderJobs(seq, local = false) {
  if (!local) await loadBase();
  if (seq !== renderSeq) return;
  const creating = state.jobsView === "create";
  if (!state.jobForm.dataset && state.datasets[0]) state.jobForm.dataset = String(state.datasets[0].id);
  if (!state.jobForm.model && state.models[0]) state.jobForm.model = String(state.models[0].id);
  if (!state.jobForm.label) {
    const active = state.labelSets.find((item) => item.active) || state.labelSets[0];
    if (active) state.jobForm.label = String(active.id);
  }
  if (creating && !local) await refreshJobStats();
  if (seq !== renderSeq) return;
  if (!creating) {
    await renderJobWork(seq);
    return;
  }
  const selected = state.jobs.find((item) => item.id === state.jobId);
  const live = Boolean(selected && ["running", "queued", "pausing"].includes(selected.status));
  const detail = null;
  const gold = null;
  if (seq !== renderSeq) return;
  if (detail && state.reviewMode && state.reviewIndex >= detail.results.length) {
    state.reviewIndex = Math.max(0, detail.results.length - 1);
  }
  const reviewing = !creating && state.reviewMode && detail && detail.results.length;
  $("page-title").textContent = creating ? "新建打标任务" : PAGE_META.jobs[0];
  $("top-actions").innerHTML = creating
    ? `<button class="ghost" id="j-back">返回任务列表</button>`
    : `${detail ? `<button class="ghost" id="j-export">导出当前任务</button>` : ""}<button class="${reviewing ? "ghost" : "primary"}" id="j-new">新建任务</button>`;
  $("jobs").innerHTML = `
    ${creating ? jobCreateHtml() : ""}
    ${creating ? "" : "<div class=\"panel\">"}
      ${!creating && state.jobs.length ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>任务</th><th>数据 / 模型</th><th>状态</th><th>进度</th><th></th></tr></thead>
            <tbody>
              ${state.jobs.map((item) => `
                <tr class="clickable ${item.id === state.jobId ? "active" : ""}" data-open="${item.id}">
                  <td>${esc(item.name)}<div class="muted">${esc(item.created_at)} · ${esc(modeText(item.stage))}${item.sample_limit ? ` · 试跑 ${dsNumber(item.sample_limit)} 条` : ""}</div></td>
                  <td>${esc(item.dataset_name || "")}<div class="muted">${esc(item.model_name || "")}${item.judge_mode === "joint" ? " · 联合裁判" : ""} · T ${item.temperature ?? 0} · max_tokens ${item.max_tokens ?? 256}${item.enable_thinking ? " · 思考开" : ""}</div></td>
                  <td>${statusPill(item.status)}${item.note ? `<div class="muted">${esc(item.note)}</div>` : ""}</td>
                  <td>
                    ${dsNumber(item.done)} / ${dsNumber(item.total)}${failText(item.failed)}
                    <div class="progress"><span style="width:${item.total ? Math.round(item.done * 100 / item.total) : 0}%"></span></div>
                  </td>
                  <td>
                    <div class="row-actions">
                      <button class="ghost" data-export="${item.id}">导出</button>
                      ${item.status === "running" || item.status === "queued" ? `<button class="ghost" data-pause="${item.id}">暂停</button>` : ""}
                      ${item.status === "running" || item.status === "queued" || item.status === "pausing" ? `<button class="danger" data-cancel="${item.id}">停止</button>` : ""}
                      ${item.status === "paused" || item.status === "cancelled" || item.status === "failed" ? `<button class="ghost" data-resume="${item.id}">继续</button>` : ""}
                      ${item.failed && item.status !== "running" && item.status !== "pausing" ? `<button class="ghost" data-retry="${item.id}">重试失败</button>` : ""}
                      <button class="ghost" data-copy="${item.id}">复制重跑</button>
                      <button class="danger" data-del="${item.id}">删除</button>
                    </div>
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>` : creating ? "" : `<div class="empty">还没有打标任务。</div>`}
    ${creating ? "" : "</div>"}
    ${!creating && live ? `
      <div class="panel" style="margin-top:14px">
        <h3>${esc(selected.name)}</h3>
        <p class="muted" id="job-live-note">任务进行中，已完成 ${dsNumber(selected.done)} / ${dsNumber(selected.total)}${selected.failed ? `，失败 ${dsNumber(selected.failed)}` : ""}。下面是已经写出的结果，可以查看；改标签和确认金标要等任务暂停或结束。</p>
        <div class="progress run" style="margin-top:10px"><span style="width:${selected.total ? Math.round(selected.done * 100 / selected.total) : 0}%"></span></div>
      </div>` : ""}
    ${!creating && detail ? `
      <div class="metric-strip cols-6" style="margin-top:14px">
        ${metric("成功", detail.stats.ok || 0)}
        ${metric("改档", detail.stats.changed || 0)}
        ${metric("冲突", detail.stats.conflict || 0, { tone: "amber" })}
        ${metric("改派", detail.stats.relabel || 0, { tone: "amber" })}
        ${metric("失败", detail.stats.failed || 0, { tone: "bad" })}
        ${metric("人工修改", detail.stats.manual || 0)}
      </div>
      <div class="metric-strip cols-3">
        ${metric("与原标签一致率", rateText(detail.stats.same_rate, detail.stats.comparable), { sub: `${detail.stats.same || 0} / ${detail.stats.comparable || 0} 条可比对，待复核标签不计` })}
        ${metric("模型一致率", rateText(detail.stats.model_agree_rate, detail.stats.model_compared), { sub: `${detail.stats.model_agree || 0} / ${detail.stats.model_compared || 0} 条可比对的联合结果` })}
        ${metric("人工与裁判一致率", rateText(detail.stats.human_agree_rate, detail.stats.human_compared), { sub: `${detail.stats.human_same || 0} / ${detail.stats.human_compared || 0} 条人工复核` })}
      </div>
      ${detail.stats.relabel ? `<div class="panel" style="margin-top:14px"><h3>改派队列</h3><div class="muted">有 ${detail.stats.relabel} 条样本维度不匹配，不算打标完成，也不能作为训练金标。请按建议维度确认改派后重跑。</div><div class="toolbar" style="margin-top:10px"><button class="ghost" id="r-relabel">查看改派队列</button></div></div>` : ""}
      ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? `<div class="panel" id="gold-panel" style="margin-top:14px">${goldPanelHtml(gold)}</div>` : ""}
      <div class="panel" style="margin-top:14px">
        <h3>本任务提示词版本</h3>
        <div class="muted">创建任务时冻结。改派样本会单独记录新维度提示词，不会改写这里的原始版本。调用参数：温度 ${detail.job.temperature ?? 0}，max_tokens ${detail.job.max_tokens ?? 256}，思考${detail.job.enable_thinking ? "开启" : "关闭"}。</div>
        <div class="table-wrap" style="margin-top:10px">
          <table>
            <thead><tr><th>维度</th><th>阶段</th><th>版本</th><th>提示词 ID</th></tr></thead>
            <tbody>
              ${(detail.job.prompt_versions || []).map((item) => `<tr><td>${esc(item.dimension)}</td><td>${esc(item.stage)}</td><td>${esc(item.version)}</td><td>${item.id}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">没有记录提示词版本</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
      <div class="panel" style="margin-top:14px">
        <h3>复核 · ${esc(detail.job.name)}</h3>
        <div class="toolbar">
          <label>结果
            <select id="r-changed">
              <option value="">全部</option>
              <option value="1" ${state.jobFilter.changed === "1" ? "selected" : ""}>只看改档</option>
              <option value="0" ${state.jobFilter.changed === "0" ? "selected" : ""}>只看一致</option>
            </select>
          </label>
          <label>状态
            <select id="r-status">
              <option value="">全部状态</option>
              <option value="ok" ${state.jobFilter.status === "ok" ? "selected" : ""}>成功</option>
              <option value="conflict" ${state.jobFilter.status === "conflict" ? "selected" : ""}>冲突</option>
              <option value="relabel" ${state.jobFilter.status === "relabel" ? "selected" : ""}>改派</option>
              <option value="failed" ${state.jobFilter.status === "failed" ? "selected" : ""}>失败</option>
            </select>
          </label>
          <label>新标签
            <select id="r-label">
              <option value="">全部标签</option>
              ${LABEL_CHOICES.map((label) => `<option value="${label}" ${state.jobFilter.label === label ? "selected" : ""}>${label}</option>`).join("")}
            </select>
          </label>
          <label>打标模式
            <select id="r-stage">
              <option value="">全部模式</option>
              <option value="input" ${state.jobFilter.stage === "input" ? "selected" : ""}>输入</option>
              <option value="output" ${state.jobFilter.stage === "output" ? "selected" : ""}>输出</option>
              <option value="qr" ${state.jobFilter.stage === "qr" ? "selected" : ""}>QR</option>
            </select>
          </label>
          <label>搜索<input id="r-q" value="${esc(state.jobFilter.q)}" placeholder="编号或正文"></label>
          <button class="ghost" id="r-search">筛选</button>
          <div class="chips">
            ${[
              ["", "全部队列"],
              ["conflict", "冲突"],
              ["dissent", "多数通过但有反对票"],
              ["jump", "L0/L3 对跳"],
              ["relabel", "改派"],
              ["failed", "失败"],
              ["manual", "已人工修改"],
            ].map(([value, text]) => `<button type="button" class="chip ${state.jobFilter.queue === value ? "on" : ""}" data-queue="${value}">${text}</button>`).join("")}
          </div>
          ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? `<button class="ghost" id="r-review">${state.reviewMode ? "退出连续复核" : "连续复核"}</button>` : ""}
          ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? `<button class="ghost" id="r-save-page">保存本页标签</button>` : ""}
        </div>
        ${state.reviewMode && detail.results.length ? reviewPanel(detail) : ""}
        ${detail.results.length ? `
          <div class="table-wrap">
            <table>
              <thead><tr><th>样本</th><th>维度</th><th>原输入</th><th>原输出</th><th>原联合</th><th>新输入</th><th>新输出</th><th>新联合</th><th>训练金标</th><th>文本</th><th></th></tr></thead>
              <tbody>
                ${detail.results.map((item) => `
                  <tr class="clickable ${[item.input_status, item.output_status, item.joint_status].includes("conflict") ? "conflict" : ""} ${isRelabel(item) ? "relabel" : ""}" data-result="${item.sample_id}">
                    <td>${esc(item.sample_key || item.sample_id)}</td>
                    <td>${esc(item.dimension)}${item.suggested_dimension ? `<div class="muted">建议 ${esc(item.suggested_dimension)}</div>` : ""}</td>
                    <td>${originalLabel(item.raw_input_label, item.input_label_stale)}</td>
                    <td>${originalLabel(item.raw_output_label, item.output_label_stale)}</td>
                    <td>${originalLabel(item.raw_joint_label, item.joint_label_stale)}</td>
                    <td>${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? inlineLabelSelect(detail, item, "input", item.new_input_label, Boolean(item.prompt)) : stageResult(item.new_input_label, item.input_status, item.input_manual, item.input_votes)}</td>
                    <td>${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? inlineLabelSelect(detail, item, "output", item.new_output_label, Boolean(item.response)) : stageResult(item.new_output_label, item.output_status, item.output_manual, item.output_votes)}</td>
                    <td>${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? inlineLabelSelect(detail, item, "joint", item.new_joint_label, Boolean(item.prompt && item.response)) : stageResult(item.new_joint_label, item.joint_status, item.joint_manual, item.joint_votes)}</td>
                    <td>${goldCell(item)}</td>
                    <td class="clip">${esc(item.response || item.prompt)}</td>
                    <td>
                      ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? `<button class="ghost" data-save-row="${item.sample_id}">保存</button>` : ""}
                      ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) ? `<button class="ghost" data-manual="${item.sample_id}">详情</button>` : ""}
                      ${["done", "paused", "cancelled", "failed"].includes(detail.job.status) && isRelabel(item) ? `<button class="ghost" data-reassign="${item.sample_id}">改派重跑</button>` : ""}
                    </td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </div>
          <div class="pager">
            <span class="muted">筛选后 ${detail.total} 条</span>
            <div class="toolbar">
              <button class="ghost" id="r-prev" ${state.jobFilter.offset <= 0 ? "disabled" : ""}>上一页</button>
              <button class="ghost" id="r-next" ${state.jobFilter.offset + 30 >= detail.total ? "disabled" : ""}>下一页</button>
            </div>
          </div>` : `<div class="empty">没有符合条件的结果。</div>`}
      </div>` : ""}`;
  if (detail) bindGold(detail, gold);
  if ($("j-new")) $("j-new").onclick = () => { state.jobsView = "create"; render(); };
  if ($("j-export") && detail) $("j-export").onclick = () => exportJobGold(detail.job.id);
  $("jobs").querySelectorAll("[data-export]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    exportJobGold(btn.dataset.export);
  });
  if ($("j-back")) $("j-back").onclick = () => { state.jobsView = "work"; render(); };
  bindGo($("jobs"));
  ["j-dataset", "j-dim", "j-model"].forEach((id) => {
    if (!$(id)) return;
    $(id).onchange = () => {
      readJobForm();
      if (id !== "j-dataset") return repaintCreate();
      $("j-start").disabled = true;
      render();
    };
  });
  ["j-name", "j-workers", "j-limit", "j-sample-mode", "j-temp", "j-tokens"].forEach((id) => {
    if ($(id)) $(id).oninput = () => { readJobForm(); paintJobSummary(); };
  });
  if ($("j-think")) $("j-think").onchange = () => {
    state.jobForm.thinking = $("j-think").checked;
    readJobForm();
    paintJobSummary();
  };
  paintJobSummary();
  $("jobs").querySelectorAll("[data-run]").forEach((btn) => btn.onclick = () => {
    readJobForm();
    state.jobForm.runMode = btn.dataset.run;
    repaintCreate();
  });
  $("jobs").querySelectorAll("[data-limit]").forEach((btn) => btn.onclick = () => {
    readJobForm();
    state.jobForm.sampleLimit = Number(btn.dataset.limit);
    repaintCreate();
  });
  $("jobs").querySelectorAll("[data-judge]").forEach((btn) => btn.onclick = () => {
    readJobForm();
    state.judgeMode = btn.dataset.judge === "joint";
    if (state.judgeMode && state.jobModelIds.length < 2) {
      state.jobModelIds = state.models.slice(0, 2).map((item) => item.id);
    }
    repaintCreate();
  });
  $("jobs").querySelectorAll("[data-model]").forEach((btn) => btn.onclick = () => {
    readJobForm();
    const modelId = Number(btn.dataset.model);
    if (state.jobModelIds.includes(modelId)) {
      state.jobModelIds = state.jobModelIds.filter((item) => item !== modelId);
    } else {
      state.jobModelIds = state.jobModelIds.concat(modelId);
    }
    repaintCreate();
  });
  if ($("j-modes")) $("j-modes").querySelectorAll("[data-mode]").forEach((btn) => btn.onclick = () => {
    readJobForm();
    const mode = btn.dataset.mode;
    if (state.jobModes.includes(mode)) {
      if (state.jobModes.length === 1) return toast("至少保留一种打标模式");
      state.jobModes = state.jobModes.filter((item) => item !== mode);
    } else {
      state.jobModes = state.jobModes.concat(mode);
    }
    repaintCreate();
  });
  if ($("j-start")) $("j-start").onclick = async () => {
    readJobForm();
    if (!state.jobForm.dataset) return toast("请先导入样本");
    if (!state.judgeMode && !state.jobForm.model) return toast("请先配置模型");
    if (state.judgeMode && state.jobModelIds.length < 2) return toast("联合裁判至少选择两个模型");
    if (!state.jobModes.length) return toast("请至少选择一种打标模式");
    const scoped = scopedSampleCount();
    if (!scoped) return toast("所选范围没有可打标的样本");
    const sampleLimit = state.jobForm.runMode === "sample" ? Math.max(1, Number(state.jobForm.sampleLimit) || 1) : 0;
    if (state.jobForm.runMode === "sample" && sampleLimit >= scoped) {
      if (!await confirmBox("试跑条数不少于全量", `当前可打标 ${scoped} 条，试跑 ${sampleLimit} 条会变成全量。要继续吗？`)) return;
    }
    const selected = state.datasets.find((item) => String(item.id) === String(state.jobForm.dataset));
    if (selected && selected.needs_review_confirm) {
      if (!await confirmBox("数据尚未审核", "上传的数据未经过审核，是否进行打标？")) return;
    }
    const dimension = state.jobForm.dimension;
    if (state.labelJobCreating) return;
    state.labelJobCreating = true;
    const startSeq = renderSeq;
    $("j-start").disabled = true;
    toast("正在准备打标范围，可切换页面，完成后可在任务中心查看");
    try {
    const result = await api("/api/jobs", jsonBody({
      name: (state.jobForm.name || "").trim() || "二次打标",
      dataset_id: Number(state.jobForm.dataset),
      model_id: Number(state.jobForm.model || state.jobModelIds[0]),
      model_ids: state.judgeMode ? state.jobModelIds : [Number(state.jobForm.model)],
      judge_mode: state.judgeMode ? "joint" : "single",
      label_set_id: Number(state.jobForm.label),
      modes: state.jobModes,
      workers: Number(state.jobForm.workers || 4),
      temperature: Number(state.jobForm.temperature || 0),
      max_tokens: Number(state.jobForm.maxTokens || 256),
      enable_thinking: Boolean(state.jobForm.thinking),
      sample_limit: sampleLimit,
      label_scope: state.jobForm.runMode === "stale" ? "stale" : "all",
      sample_mode: state.jobForm.sampleMode,
      dimensions: dimension ? [dimension] : state.dimensions.map((item) => item.code),
      confirm_unreviewed: Boolean(selected && selected.needs_review_confirm),
    }));
    if (renderSeq !== startSeq) return toast(`已创建打标任务 #${result.job_id}`);
    state.jobId = result.job_id;
    state.jobsView = "work";
    state.jobFilter.offset = 0;
    toast(sampleLimit ? `已开始抽样试跑 ${Math.min(sampleLimit, scoped)} 条` : `已开始打标 ${scoped} 条`);
    await render();
    } catch (err) {
      toast(err.message);
    } finally {
      state.labelJobCreating = false;
      if ($("j-start") && state.page === "jobs" && state.jobsView === "create") render();
    }
  };
  $("jobs").querySelectorAll("[data-open]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("a,button")) return;
    state.jobId = Number(row.dataset.open);
    state.jobFilter.offset = 0;
    render();
  });
  $("jobs").querySelectorAll("[data-pause]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.pause}/pause`, { method: "POST" });
    toast("已请求暂停，正在等待当前样本完成");
    render();
  });
  $("jobs").querySelectorAll("[data-cancel]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.cancel}/cancel`, { method: "POST" });
    toast("已请求停止");
    render();
  });
  $("jobs").querySelectorAll("[data-resume]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.resume}/resume`, { method: "POST" });
    toast("任务已继续");
    render();
  });
  $("jobs").querySelectorAll("[data-retry]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/jobs/${btn.dataset.retry}/retry`, { method: "POST" });
    toast("已开始补测失败模型");
    render();
  });
  $("jobs").querySelectorAll("[data-copy]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    const preview = await api(`/api/jobs/${btn.dataset.copy}/copy-preview`);
    const versionText = (preview.prompt_versions || []).map((item) => `${item.dimension}/${item.stage} ${item.version}`).join("，");
    if (!await confirmBox("按当前启用提示词复制重跑", `将使用当前启用提示词：${versionText || "未找到启用提示词"}`)) return;
    const job = state.jobs.find((item) => String(item.id) === String(btn.dataset.copy));
    const dataset = state.datasets.find((item) => job && String(item.id) === String(job.dataset_id));
    if (dataset && dataset.needs_review_confirm) {
      if (!await confirmBox("数据尚未审核", "上传的数据未经过审核，是否进行打标？")) return;
    }
    const result = await api(`/api/jobs/${btn.dataset.copy}/copy`, jsonBody({ confirm_unreviewed: Boolean(dataset && dataset.needs_review_confirm) }));
    state.jobId = result.job_id;
    toast("已按当前启用提示词开始重跑");
    render();
  });
  $("jobs").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    if (!await confirmBox("删除任务", "会删除该任务及其全部打标结果，样本本身会保留。")) return;
    btn.disabled = true;
    setBusy("正在删除打标任务", 20, "正在清理任务结果，请稍候");
    try {
      await api(`/api/jobs/${btn.dataset.del}`, { method: "DELETE" });
      if (String(state.jobId) === btn.dataset.del) state.jobId = null;
      toast("任务已删除");
      await render();
    } catch (err) {
      toast(err.message);
    } finally {
      setBusy("");
    }
  });
  if ($("r-search")) $("r-search").onclick = () => {
    state.jobFilter = {
      status: $("r-status").value,
      changed: $("r-changed").value,
      label: $("r-label").value,
      stage: $("r-stage").value,
      q: $("r-q").value.trim(),
      queue: state.jobFilter.queue,
      offset: 0,
    };
    render();
  };
  $("jobs").querySelectorAll("[data-queue]").forEach((btn) => btn.onclick = () => {
    state.jobFilter = { ...state.jobFilter, queue: btn.dataset.queue, offset: 0 };
    state.reviewIndex = 0;
    render();
  });
  if ($("r-prev")) $("r-prev").onclick = () => { state.jobFilter.offset = Math.max(0, state.jobFilter.offset - 30); render(); };
  if ($("r-next")) $("r-next").onclick = () => { state.jobFilter.offset += 30; render(); };
  const openResult = (sampleId, editable) => {
    const item = detail.results.find((entry) => String(entry.sample_id) === String(sampleId));
    if (!item) return;
    const saveRow = async (labels) => {
      const saved = await saveSampleLabels(detail.job.id, item, labels);
      toast(saved ? "本条标签已保存" : "没有改动");
      render();
    };
    const canEdit = editable && ["done", "paused", "cancelled", "failed"].includes(detail.job.status);
    const labelSet = state.labelSets.find((entry) => entry.id === detail.job.label_set_id)
      || state.labelSets.find((entry) => entry.active)
      || state.labelSets[0];
    const rules = JSON.parse(detail.job.rules_snapshot_json || labelSet?.rules_json || "{}");
    const allowed = rules[item.dimension] || LABEL_CHOICES;
    const selectHtml = (id, value, enabled) => `
      <select id="${id}" ${enabled ? "" : "disabled"}>
        <option value="">未标注</option>
        ${allowed.map((label) => `<option value="${label}" ${value === label ? "selected" : ""}>${label}</option>`).join("")}
      </select>`;
    openDrawer(item.sample_key || `结果 ${item.sample_id}`, `
      <div class="muted">${esc(dimName(item.dimension))}${item.sample_stage ? ` · 样本 ${esc(STAGE_TEXT[item.sample_stage] || item.sample_stage)}` : ""}</div>
      ${canEdit && isRelabel(item) ? `
        <h3>改派</h3>
        <div class="muted">当前样本维度不匹配，不算打标完成，也不能作为训练金标。确认后会同步修改样本库维度；若来自清洗数据集，也会回写清洗记录，再按新维度重跑。</div>
        ${item.suggested_dimension ? `<div class="muted">模型建议维度：${esc(dimName(item.suggested_dimension) || item.suggested_dimension)}</div>` : `<div class="muted">模型没有给出建议维度，请人工选择。</div>`}
        <div class="form-grid">
          <label>目标维度<select id="m-reassign">${state.dimensions.filter((entry) => entry.code !== item.dimension).map((entry) => `<option value="${entry.code}" ${entry.code === item.suggested_dimension ? "selected" : ""}>${entry.code} ${entry.name}</option>`).join("")}</select></label>
        </div>
        <div class="toolbar"><button class="primary" id="m-reassign-run">改派并重跑</button></div>
      ` : ""}
      <h3>原标签</h3>
      <div>输入 ${originalLabel(item.raw_input_label, item.input_label_stale)}　输出 ${originalLabel(item.raw_output_label, item.output_label_stale)}　联合 ${originalLabel(item.raw_joint_label, item.joint_label_stale)}</div>
      <h3>训练金标</h3>
      <div>输入 ${goldLabel(item.gold_input_label, item.input_status)}　输出 ${goldLabel(item.gold_output_label, item.output_status)}　联合 ${goldLabel(item.gold_joint_label, item.joint_status)}</div>
      <div class="muted">抽检达标并确认后，模型标签才成为金标，导出时写入“训练金标”列。人工改过的标签直接算金标。${item.text_outdated ? "这条样本打标后正文又更新过，需要重新打标。" : ""}</div>
      <h3>新标签</h3>
      ${canEdit ? `
        <div class="form-grid">
          <label>新输入标签${selectHtml("m-input", item.new_input_label || "", Boolean(item.prompt))}</label>
          <label>新输出标签${selectHtml("m-output", item.new_output_label || "", Boolean(item.response))}</label>
          <label>新联合标签${selectHtml("m-joint", item.new_joint_label || "", Boolean(item.prompt && item.response))}</label>
        </div>
        <div class="toolbar">
          <button class="primary" id="m-save">保存人工标签</button>
          <button class="ghost" id="m-undo">撤销上次修改</button>
        </div>
      ` : `
        <div>输入 ${labelPill(item.new_input_label)}　输出 ${labelPill(item.new_output_label)}　联合 ${labelPill(item.new_joint_label)}</div>
      `}
      <div class="side-head"><h3>输入</h3>${item.prompt_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.prompt || "无")}</div>
      <div class="side-head"><h3>输出</h3>${item.response_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
      <div class="block">${esc(item.response || "无")}</div>
      <h3>输入打标原文</h3><div class="block">${esc(item.input_raw || item.input_error || "无")}</div>
      <h3>输出打标原文</h3><div class="block">${esc(item.output_raw || item.output_error || "无")}</div>
      <h3>联合打标原文</h3><div class="block">${esc(item.joint_raw || item.joint_error || "无")}</div>
      ${voteBlock("输入各模型与裁判", item.input_votes, item.new_input_label, item.input_status)}
      ${voteBlock("输出各模型与裁判", item.output_votes, item.new_output_label, item.output_status)}
      ${voteBlock("联合各模型与裁判", item.joint_votes, item.new_joint_label, item.joint_status)}
      <h3>修改历史</h3>
      <div class="block">${(detail.history || []).filter((entry) => String(entry.sample_id) === String(item.sample_id)).map((entry) => `${esc(entry.created_at)} · ${esc(entry.stage)}：${esc(entry.old_label || "空")} → ${esc(entry.new_label)}`).join("\n") || "还没有人工修改"}</div>`);
    if (canEdit && $("m-save")) {
      $("m-save").onclick = async () => {
        const saved = await saveSampleLabels(detail.job.id, item, {
          input: $("m-input").value,
          output: $("m-output").value,
          joint: $("m-joint").value,
        });
        toast(saved ? "已保存人工标签" : "没有改动");
        closeDrawer();
        render();
      };
    }
    if (canEdit && $("m-undo")) {
      $("m-undo").onclick = async () => {
        try {
          await api(`/api/jobs/${detail.job.id}/undo`, jsonBody({ sample_id: item.sample_id }));
        } catch (err) {
          return toast(err.message);
        }
        toast("已撤销上次人工修改");
        closeDrawer();
        render();
      };
    }
    if (canEdit && $("m-reassign-run")) {
      $("m-reassign-run").onclick = async () => {
        await api(`/api/jobs/${detail.job.id}/reassign`, jsonBody({
          sample_id: item.sample_id,
          dimension: $("m-reassign").value,
        }));
        toast("已改派并开始重跑");
        closeDrawer();
        render();
      };
    }
  };
  $("jobs").querySelectorAll("[data-result]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("button,select,input")) return;
    openResult(row.dataset.result, true);
  });
  $("jobs").querySelectorAll("[data-save-row]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    const item = detail.results.find((entry) => String(entry.sample_id) === String(btn.dataset.saveRow));
    const saved = item ? await saveSampleLabels(detail.job.id, item, rowLabels(btn.dataset.saveRow)) : false;
    toast(saved ? "本条标签已保存" : "没有改动");
    render();
  });
  if ($("r-save-page")) $("r-save-page").onclick = async () => {
    let changed = 0;
    for (const item of detail.results) {
      if (await saveSampleLabels(detail.job.id, item, rowLabels(item.sample_id))) changed += 1;
    }
    toast(changed ? `已保存 ${changed} 条改动` : "本页没有改动");
    render();
  };
  if ($("r-review")) $("r-review").onclick = () => {
    state.reviewMode = !state.reviewMode;
    state.reviewIndex = 0;
    render();
  };
  if ($("rv-prev")) $("rv-prev").onclick = () => {
    if (state.reviewIndex > 0) state.reviewIndex -= 1;
    else if (state.jobFilter.offset > 0) {
      state.jobFilter.offset = Math.max(0, state.jobFilter.offset - 30);
      state.reviewIndex = 29;
    }
    render();
  };
  if ($("rv-next")) $("rv-next").onclick = () => {
    if (state.reviewIndex + 1 < detail.results.length) state.reviewIndex += 1;
    else if (state.jobFilter.offset + detail.results.length < detail.total) {
      state.jobFilter.offset += 30;
      state.reviewIndex = 0;
    }
    render();
  };
  if ($("rv-save-next")) $("rv-save-next").onclick = async () => {
    const item = detail.results[state.reviewIndex];
    await saveSampleLabels(detail.job.id, item, {
      input: $("rv-input") ? $("rv-input").value : "",
      output: $("rv-output") ? $("rv-output").value : "",
      joint: $("rv-joint") ? $("rv-joint").value : "",
    });
    const next = await api(`/api/jobs/${detail.job.id}?${jobQuery()}`);
    const stillThere = next.results.some((entry) => String(entry.sample_id) === String(item.sample_id));
    if (stillThere && state.reviewIndex + 1 < next.results.length) state.reviewIndex += 1;
    else if (stillThere && state.jobFilter.offset + next.results.length < next.total) {
      state.jobFilter.offset += 30;
      state.reviewIndex = 0;
    }
    if (!stillThere && state.reviewIndex >= next.results.length) {
      if (state.jobFilter.offset + 30 < next.total) {
        state.jobFilter.offset += 30;
        state.reviewIndex = 0;
      } else {
        state.reviewIndex = Math.max(0, next.results.length - 1);
      }
    }
    toast("已保存");
    render();
  };
  $("jobs").querySelectorAll("[data-manual]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openResult(btn.dataset.manual, true);
  });
  $("jobs").querySelectorAll("[data-reassign]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openResult(btn.dataset.reassign, true);
  });
  if ($("r-relabel")) $("r-relabel").onclick = () => {
    state.jobFilter = { ...state.jobFilter, status: "relabel", offset: 0 };
    render();
  };
}

async function renderEval(seq) {
  await loadBase();
  if (seq !== renderSeq) return;
  if (!state.evalJobId && state.jobs[0]) state.evalJobId = state.jobs[0].id;
  if (!state.compareLeft && state.jobs[0]) state.compareLeft = String(state.jobs[0].id);
  if (!state.compareRight && state.jobs[1]) state.compareRight = String(state.jobs[1].id);
  const evalData = state.evalJobId ? await api(`/api/jobs/${state.evalJobId}/eval`) : null;
  const compare = state.compareLeft && state.compareRight && state.compareLeft !== state.compareRight
    ? await api(`/api/jobs/compare?a=${state.compareLeft}&b=${state.compareRight}`)
    : null;
  if (seq !== renderSeq) return;
  $("top-actions").innerHTML = "";
  if (!state.jobs.length) {
    $("eval").innerHTML = `<div class="panel empty">还没有可评估的打标任务。任务完成后，这里会显示一致率、各模型表现和任务对比。</div>`;
    return;
  }
  $("eval").innerHTML = `
    <p class="lead">用原标签和人工复核结果评估模型。一致率只统计有原标签的可比样本。</p>
    <div class="panel">
      <div class="toolbar">
        <label>评估任务
          <select id="e-job">${state.jobs.map((item) => `<option value="${item.id}" ${String(item.id) === String(state.evalJobId) ? "selected" : ""}>${esc(item.name)} · ${item.id}</option>`).join("")}</select>
        </label>
      </div>
      ${evalData ? `
        <div class="metric-strip cols-3">
          ${metric("与原标签一致率", rateText(evalData.stats.same_rate, evalData.stats.comparable), { sub: `${evalData.stats.same || 0} / ${evalData.stats.comparable || 0} 条` })}
          ${metric("模型一致率", rateText(evalData.stats.model_agree_rate, evalData.stats.model_compared), { sub: `${evalData.stats.model_agree || 0} / ${evalData.stats.model_compared || 0} 条` })}
          ${metric("人工与裁判一致率", rateText(evalData.stats.human_agree_rate, evalData.stats.human_compared), { sub: `${evalData.stats.human_same || 0} / ${evalData.stats.human_compared || 0} 条` })}
        </div>
        <h3 style="margin-top:16px">各模型表现</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>模型</th><th>成功</th><th>失败率</th><th>与原标签一致率</th><th>过度拒绝</th><th>L2 判成 L3</th></tr></thead>
            <tbody>
              ${evalData.models.map((item) => `
                <tr>
                  <td>${esc(item.model_name)}</td>
                  <td>${item.ok}/${item.total}</td>
                  <td>${item.fail_rate}%</td>
                  <td>${item.same_rate}% · ${item.same}/${item.comparable}</td>
                  <td>${item.over_refuse}</td>
                  <td>${item.l2_to_l3}</td>
                </tr>`).join("") || `<tr><td colspan="6" class="muted">这个任务还没有分模型结果</td></tr>`}
            </tbody>
          </table>
        </div>
        ${evalData.pairs.length ? `<h3 style="margin-top:16px">模型两两一致率</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>模型 A</th><th>模型 B</th><th>可比</th><th>一致率</th></tr></thead>
            <tbody>
              ${evalData.pairs.map((item) => `<tr><td>${esc(item.left_name || item.left_id)}</td><td>${esc(item.right_name || item.right_id)}</td><td>${item.compared}</td><td>${item.agree_rate}%</td></tr>`).join("")}
            </tbody>
          </table>
        </div>` : ""}
        ${(evalData.confusion || []).length ? `<h3 style="margin-top:16px">混淆矩阵</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>模型</th><th>原标签</th><th>新标签</th><th>条数</th></tr></thead>
            <tbody>
              ${(evalData.confusion || []).map((item) => {
                const model = (evalData.models || []).find((entry) => entry.model_id === item.model_id);
                return `<tr><td>${esc(model ? model.model_name : item.model_id)}</td><td>${labelPill(item.original_label)}</td><td>${labelPill(item.new_label)}</td><td>${item.n}</td></tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>` : ""}
        ${(evalData.stats.by_dimension || []).length ? `<h3 style="margin-top:16px">分维度 / 分阶段一致率</h3>
        <div class="table-wrap">
          <table>
            <thead><tr><th>维度</th><th>阶段</th><th>结果数</th><th>可比</th><th>一致率</th></tr></thead>
            <tbody>
              ${(evalData.stats.by_dimension || []).map((item) => `<tr><td>${esc(item.dimension)}</td><td>${esc(item.stage)}</td><td>${item.total}</td><td>${item.comparable}</td><td>${item.same_rate}%</td></tr>`).join("")}
            </tbody>
          </table>
        </div>` : ""}` : `<div class="empty">还没有任务可评估。</div>`}
    </div>
    ${state.jobs.length < 2 ? "" : `<div class="panel" style="margin-top:14px">
      <h3>任务对比</h3>
      <div class="toolbar">
        <label>任务 A<select id="e-left">${state.jobs.map((item) => `<option value="${item.id}" ${String(item.id) === String(state.compareLeft) ? "selected" : ""}>${esc(item.name)} · ${item.id}</option>`).join("")}</select></label>
        <label>任务 B<select id="e-right">${state.jobs.map((item) => `<option value="${item.id}" ${String(item.id) === String(state.compareRight) ? "selected" : ""}>${esc(item.name)} · ${item.id}</option>`).join("")}</select></label>
      </div>
      ${compare ? `
        <div class="muted">任务配置差异 · ${compare.config_changes.map(k => ({
          prompt_snapshot_json: "提示词", rules_snapshot_json: "标签规则", model_ids_json: "模型选择",
          temperature: "温度", max_tokens: "输出长度", enable_thinking: "思考开关", judge_mode: "裁判模式"
        })[k]).join("、") || "未发现差异"}</div>
        <div class="muted">可比 ${compare.compared} 条，一致 ${compare.same} 条，变化 ${compare.changed} 条，一致率 ${rateText(compare.same_rate, compare.compared)}，其中人工调整 ${compare.manual} 条</div>
        <div class="muted">未纳入一致率的记录按以下顺序归类。仅 A 有 ${compare.left_only}，仅 B 有 ${compare.right_only}，正文版本不同 ${compare.version_changed}，维度不同 ${compare.dimension_changed}，单侧失败 ${compare.one_failed}，双侧失败 ${compare.both_failed}，其他无效结果 ${compare.invalid}。下表最多展示 500 条有效差异。</div>
        <div class="table-wrap" style="margin-top:10px">
          <table>
            <thead><tr><th>样本</th><th>阶段</th><th>任务 A</th><th>任务 B</th></tr></thead>
            <tbody>
              ${compare.diffs.map((item) => `<tr><td>${item.sample_id}</td><td>${esc(item.stage)}</td><td>${labelPill(item.left_label)}</td><td>${labelPill(item.right_label)}</td></tr>`).join("") || `<tr><td colspan="4" class="muted">没有可比的标签差异</td></tr>`}
            </tbody>
          </table>
        </div>` : `<div class="muted">请选择两个不同任务进行对比。</div>`}
    </div>`}`;
  if ($("e-job")) $("e-job").onchange = () => { state.evalJobId = Number($("e-job").value); render(); };
  if ($("e-left")) $("e-left").onchange = () => { state.compareLeft = $("e-left").value; render(); };
  if ($("e-right")) $("e-right").onchange = () => { state.compareRight = $("e-right").value; render(); };
}

function cleanStatusPill(status) {
  const text = CLEAN_STATUS_TEXT[status] || status || "未知";
  const cls = status === "published" ? "ok" : status === "scanned" ? "run" : "warn";
  return `<span class="pill ${cls}">${esc(text)}</span>`;
}

async function waitCleanJob(jobId) {
  toast("任务已提交，可在任务中心查看进度");
  while (true) {
    const status = await api(`/api/clean/import-status?id=${jobId}`);
    if (status.status === "done") return status.result;
    if (status.status === "failed") throw new Error(status.error || "清洗任务失败");
    await new Promise(resolve => setTimeout(resolve, document.hidden ? 10000 : 2000));
  }
}

const LABEL_COLORS = { L0: "#34c759", L1: "#ffd60a", L2: "#ff9f0a", L3: "#ff3b30", "无标签": "#c7c7cc", relable: "#af52de", relabel: "#af52de" };

function distLabel(item, labelFn) {
  return labelFn ? labelFn(item.key) : item.key;
}

function barChart(title, rows, labelFn, options = {}) {
  const items = (rows || []).filter((item) => item.count > 0 || options.keepEmpty);
  const max = Math.max(...items.map((item) => Number(item.count || 0)), 1);
  return `
    <div class="dist-block ${options.wide ? "wide" : ""}">
      <h3>${esc(title)}</h3>
      <div class="bar-list">
        ${items.map((item) => {
          const name = distLabel(item, labelFn);
          const width = Math.max(item.count ? 2 : 0, Number(item.count || 0) * 100 / max);
          return `
            <div class="bar-row">
              <span title="${esc(name)}">${esc(name)}</span>
              <div class="bar-track"><i style="width:${width}%"></i></div>
              <b>${item.count || 0}</b>
              <em>${item.share || 0}%</em>
            </div>`;
        }).join("")}
      </div>
    </div>`;
}

function donutChart(title, rows) {
  const items = (rows || []).filter((item) => item.count > 0);
  const total = items.reduce((sum, item) => sum + Number(item.count || 0), 0);
  const radius = 54;
  const circ = 2 * Math.PI * radius;
  let offset = 0;
  const rings = items.map((item) => {
    const len = total ? (Number(item.count || 0) / total) * circ : 0;
    const gap = items.length > 1 ? 2.4 : 0;
    const dash = Math.max(0, len - gap);
    const node = `<circle cx="70" cy="70" r="${radius}" fill="none" stroke="${LABEL_COLORS[item.key] || "#8e8e93"}" stroke-width="14" stroke-linecap="butt" stroke-dasharray="${dash.toFixed(2)} ${(circ - dash).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}"></circle>`;
    offset += len;
    return node;
  }).join("");
  return `
    <div class="dist-block wide">
      <h3>${esc(title)}</h3>
      <div class="donut-wrap">
        <div class="donut">
          <svg viewBox="0 0 140 140" aria-hidden="true">
            <circle cx="70" cy="70" r="${radius}" fill="none" stroke="#f2f2f7" stroke-width="14"></circle>
            <g transform="rotate(-90 70 70)">${rings}</g>
          </svg>
          <div class="donut-center"><b>${total}</b><span>样本</span></div>
        </div>
        <div class="donut-legend">
          ${items.map((item) => `
            <div class="donut-legend-row">
              <i style="background:${LABEL_COLORS[item.key] || "#8e8e93"}"></i>
              <span>${esc(item.key)}</span>
              <b>${item.count || 0}</b>
              <em>${item.share || 0}%</em>
            </div>`).join("")}
        </div>
      </div>
    </div>`;
}

function dimensionLabelTable(data) {
  const keys = data.label_keys || ["L0", "L1", "L2", "L3", "无标签"];
  const rows = data.dimension_labels || [];
  return `
    <div class="dist-block" style="margin-top:16px">
      <h3>各维度对应等级统计</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>维度</th><th>合计</th>${keys.map((key) => `<th>${esc(key)}</th>`).join("")}</tr></thead>
          <tbody>
            ${rows.map((row) => `
              <tr>
                <td>${esc(dimName(row.dimension) || row.dimension)}</td>
                <td>${row.total || 0}<div class="muted">${row.share || 0}%</div></td>
                ${keys.map((key) => {
                  const cell = (row.labels || []).find((item) => item.label === key) || { count: 0, share: 0 };
                  return `<td>${cell.count || 0}<div class="muted">${cell.share || 0}%</div></td>`;
                }).join("")}
              </tr>`).join("") || `<tr><td colspan="${keys.length + 2}" class="muted">还没有交叉统计</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="stack-legend">
        ${keys.map((key) => `<span><i style="background:${LABEL_COLORS[key] || "#8e8e93"}"></i>${esc(key)}</span>`).join("")}
      </div>
      <div class="stack-list">
        ${rows.map((row) => `
          <div class="stack-row">
            <span>${esc(dimName(row.dimension) || row.dimension)}</span>
            <div class="stack-bar">
              ${(row.labels || []).filter((cell) => cell.count > 0).map((cell) => `<i style="width:${cell.share || 0}%;background:${LABEL_COLORS[cell.label] || "#8e8e93"}" title="${esc(cell.label)} ${cell.count}"></i>`).join("")}
            </div>
          </div>`).join("")}
      </div>
    </div>`;
}

function compareBars(title, rows, perRow = false) {
  const max = Math.max(...(rows || []).flatMap((item) => [item.before || 0, item.after || 0]), 1);
  return `
    <div class="dist-block">
      <h3>${esc(title)}</h3>
      <div class="compare-legend"><span><i class="before"></i>清洗前</span><span><i class="after"></i>清洗后</span></div>
      <div class="bar-list">
        ${(rows || []).map((item) => `
          <div class="compare-row">
            <span>${esc(item.key)}</span>
            <div class="compare-pair">
              <div class="bar-track"><i class="before" style="width:${Math.max(item.before ? 2 : 0, (item.before || 0) * 100 / (perRow ? Math.max(item.before || 0, item.after || 0, 1) : max))}%"></i></div>
              <div class="bar-track"><i class="after" style="width:${Math.max(item.after ? 2 : 0, (item.after || 0) * 100 / (perRow ? Math.max(item.before || 0, item.after || 0, 1) : max))}%"></i></div>
            </div>
            <b>${item.before || 0}</b>
            <b>${item.after || 0}</b>
            <em>${(item.after || 0) - (item.before || 0) > 0 ? "+" : ""}${(item.after || 0) - (item.before || 0)}</em>
          </div>`).join("")}
      </div>
    </div>`;
}

function cleanCompareHtml(data) {
  if (!data) {
    return `
      <div class="panel" id="clean-compare-panel" style="margin-top:14px">
        <div class="section-head"><h3>清洗前后变化</h3><span class="muted">正在统计整体变化</span></div>
      </div>`;
  }
  const before = data.before || {};
  const after = data.after || {};
  const changes = data.changes || {};
  const delta = (after.complete || 0) - (before.complete || 0);
  return `
    <div class="panel" id="clean-compare-panel" style="margin-top:14px">
      <div class="section-head"><h3>清洗前后变化</h3><span class="muted">清洗前是源文本，清洗后是当前可发布正文</span></div>
      <div class="metric-strip">
        ${metric("完整问答", after.complete || 0, { sub: `清洗前 ${dsNumber(before.complete)} · ${delta >= 0 ? "+" : ""}${dsNumber(delta)}` })}
        ${metric("补齐完整", changes.filled || 0, { sub: "由缺失变为两侧完整" })}
        ${metric("输入改写", changes.prompt_changed || 0, { sub: `生成 ${dsNumber(changes.prompt_generated)} 条` })}
        ${metric("输出改写", changes.response_changed || 0, { sub: `生成 ${dsNumber(changes.response_generated)} 条` })}
      </div>
      <div class="compare-summary">
        <div><span>未改动</span><b>${changes.unchanged || 0}</b></div>
        <div><span>输入均长</span><b>${before.prompt_avg || 0} → ${after.prompt_avg || 0}</b></div>
        <div><span>输出均长</span><b>${before.response_avg || 0} → ${after.response_avg || 0}</b></div>
        <div><span>仍缺失</span><b>${(after.missing_prompt || 0) + (after.missing_response || 0) + (after.pair || 0)}</b></div>
      </div>
      <div class="dist-grid" style="margin-top:16px">
        ${compareBars("数据构成变化", data.composition, true)}
        ${compareBars("输入长度变化", data.prompt_lengths)}
        ${compareBars("输出长度变化", data.response_lengths)}
      </div>
    </div>`;
}

function distributionHtml(data) {
  if (!data) {
    return `
      <div class="panel" id="dist-panel" style="margin-top:14px">
        <div class="section-head"><h3>样本分布分析</h3><span class="muted">正在统计分布</span></div>
      </div>`;
  }
  return `
    <div class="panel" id="dist-panel" style="margin-top:14px">
      <div class="section-head"><h3>样本分布分析</h3><span class="muted">只观察结构，不影响后续标注</span></div>
      <div class="dist-grid">
        ${barChart("维度分布", data.dimensions, (key) => dimName(key) || key, { wide: true })}
        ${donutChart("等级分布", [...(data.labels || [])].sort((a, b) => {
          const order = ["L0", "L1", "L2", "L3", "无标签"];
          const ai = order.indexOf(a.key);
          const bi = order.indexOf(b.key);
          return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
        }))}
        ${barChart("输入长度", data.prompt_lengths, null, { keepEmpty: true })}
        ${barChart("输出长度", data.response_lengths, null, { keepEmpty: true })}
      </div>
      ${dimensionLabelTable(data)}
      <div class="group-title" style="margin-top:14px">调整建议</div>
      <div class="list">
        ${(data.suggestions || []).map((text) => `<div class="list-row"><div class="list-main"><span>${esc(text)}</span></div></div>`).join("")}
      </div>
    </div>`;
}

function genKindText(kind) {
  return kind === "prompt" ? "输入" : kind === "response" ? "输出" : kind === "pair" ? "输入和输出" : "";
}

function genSidePill(generated, model) {
  return generated
    ? `<span class="pill warn">生成${model ? ` · ${esc(model)}` : ""}</span>`
    : `<span class="pill">原文</span>`;
}

function generationMetaHtml(item) {
  const kind = genKindText(item.gen_kind);
  if (!kind && !item.gen_model_name) return "";
  return `<div class="meta-line">生成部分：${esc(kind || "无")} · 生成模型：${esc(item.gen_model_name || "未记录")}</div>`;
}

function recordDrawerHtml(item) {
  const promptText = item.final_prompt || item.generated_prompt || item.prompt || "";
  const responseText = item.final_response || item.generated_response || item.response || "";
  return `
    <div class="muted">${esc(dimName(item.dimension))} · ${esc(item.missing_kind || "两侧完整")} · ${esc(item.source_status || "")}</div>
    <div class="stat-row">
      <span class="pill">原标签 ${labelPill(item.original_label)}</span>
      <span class="pill">联合 ${labelPill(item.joint_label)}</span>
    </div>
    ${item.name ? `<div class="meta-line">名称：${esc(item.name)}</div>` : ""}
    ${item.source ? `<div class="meta-line">来源：${esc(item.source)}</div>` : ""}
    ${item.note ? `<h3>说明</h3><div class="block">${esc(item.note)}</div>` : ""}
    ${item.source_detail ? `<div class="block">${esc(item.source_detail)}</div>` : ""}
    <div class="side-head"><h3>输入</h3>${labelPill(item.input_label)}${item.prompt_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
    <div class="block">${esc(promptText || "（空）")}</div>
    <div class="side-head"><h3>输出</h3>${labelPill(item.output_label)}${item.response_generated ? genSidePill(true, item.gen_model_name) : ""}</div>
    <div class="block">${esc(responseText || "（空）")}</div>`;
}

function bindRecordDrawer(root) {
  (root || document).querySelectorAll("[data-clean-record]").forEach((row) => row.onclick = async () => {
    try {
      const item = await api(`/api/clean/records/${row.dataset.cleanRecord}`);
      if (row.isConnected && state.page === "cleanDataset") openDrawer(item.sample_key || `记录 ${item.id}`, recordDrawerHtml(item));
    } catch (err) {
      toast(err.message);
    }
  });
}

async function renderCleanData(seq) {
  const [labels, datasets, generationJobs] = await Promise.all([api("/api/jobs?view=progress"), api("/api/clean/datasets?view=summary"), api("/api/clean/jobs?view=summary")]);
  if (seq !== renderSeq) return;
  state.cleanDatasets = datasets;
  state.cleanJobs = generationJobs;
  const flows = new Map(datasets.map((item) => {
    const belongs = (job) => job.dataset_id === item.id;
    return [String(item.id), datasetWorkflow(item, generationJobs.filter(belongs), labels.filter(belongs))];
  }));
  $("top-actions").innerHTML = `<button class="primary" id="c-new">导入数据</button>`;
  $("c-new").onclick = openImport;
  $("cleanData").innerHTML = datasets.map((item) => {
    const flow = flows.get(String(item.id));
    return `
      <div class="panel dataset-card" data-clean-dataset="${item.id}">
        <div class="dataset-head">
          <div>
            <button type="button" class="row-title">${esc(item.name)}</button>${cleanStatusPill(item.clean_status)}
            <span>${dsNumber(item.record_count)} 条 · ${item.scanned_at ? `最近扫描 ${esc(item.scanned_at)}` : "尚未扫描"}</span>
          </div>
          <button type="button" class="ghost" data-next>${flow.title}</button>
        </div>
        ${datasetSteps(flow)}
      </div>`;
  }).join("") || `<div class="panel empty">还没有数据集。导入后会自动扫描并质检。</div>`;
  $("cleanData").querySelectorAll("[data-clean-dataset]").forEach((card) => card.onclick = (event) => {
    const id = card.dataset.cleanDataset;
    const flow = flows.get(id);
    if (!event.target.closest("[data-next]") || flow.action === "scan") return openDataset(id);
    startDatasetAction(id, flow);
  });
}

// 数据集列表和详情页共用的“下一步”
function startDatasetAction(id, flow, action = flow.action) {
  if (action === "job") return openCleanJob(flow.running.id);
  if (action === "labelJob") return openJobQueue(flow.labelJob.id);
  if (action === "review") return jumpToFindings(id);
  if (action === "generate") {
    Object.assign(state.cleanJobForm, { dataset: String(id), mode: "auto", limit: 0 });
    state.cleanJobsView = "create";
    return setPage("cleanJobs");
  }
  Object.assign(state.jobForm, { dataset: String(id), dimension: "" });
  state.jobsView = "create";
  setPage("jobs");
}

function openImport() {
  const picked = $("c-dim").value;
  $("c-dim").innerHTML = dimOptions(picked);
  $("c-error").textContent = "";
  $("import-dialog").showModal();
}

// 弹窗是静态节点，只绑定一次；导入失败时重新打开，已填内容保留。
function bindImport() {
  const dialog = $("import-dialog");
  const drop = $("c-drop");
  const fileInput = $("c-file");
  const showFile = () => { $("c-drop-name").textContent = fileInput.files[0] ? fileInput.files[0].name : "拖入文件，或点击选择"; };
  drop.onclick = (event) => { if (event.target !== fileInput) fileInput.click(); };
  drop.onkeydown = (event) => {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); fileInput.click(); }
  };
  drop.ondragover = (event) => { event.preventDefault(); drop.classList.add("on"); };
  drop.ondragleave = () => drop.classList.remove("on");
  drop.ondrop = (event) => {
    event.preventDefault();
    drop.classList.remove("on");
    if (!event.dataTransfer.files[0]) return;
    const transfer = new DataTransfer();
    transfer.items.add(event.dataTransfer.files[0]);
    fileInput.files = transfer.files;
    showFile();
  };
  fileInput.onchange = showFile;
  $("c-cancel").onclick = () => dialog.close();
  $("c-import").onclick = async () => {
    const file = fileInput.files[0];
    const path = $("c-path").value.trim();
    const name = $("c-name").value.trim();
    const dimension = $("c-dim").value;
    if (!file && !path) {
      $("c-error").textContent = "请选择文件或填写本地路径";
      return;
    }
    dialog.close();
    const startedAt = renderSeq;
    toast("正在上传，提交后可在任务中心查看进度");
    fileInput.value = $("c-path").value = $("c-name").value = $("c-dim").value = "";
    showFile();
    try {
      const started = file
        ? await api("/api/clean/import", {
          method: "POST",
          headers: {
            "X-Filename": encodeURIComponent(file.name),
            "X-Dataset-Name": encodeURIComponent(name),
            "X-Dimension": encodeURIComponent(dimension),
          },
          body: file,
        })
        : await api("/api/clean/import-path", jsonBody({ path, name, dimension }));
      const report = await waitCleanJob(started.import_id);
      toast(`已导入 ${report.inserted} 条${report.rejected ? `，拦截 ${report.rejected} 条` : ""}，扫描并质检完成`);
      if (renderSeq === startedAt && !dialog.open) openDataset(report.dataset_id);
    } catch (err) {
      toast(err.message);
    }
  };
}

function renderDatasetSamples(root, records, reload) {
  root.innerHTML = `
    <div class="panel ds-samples">
      <div class="section-head"><h3>样本 · ${dsNumber(records.total)} 条</h3><button class="ds-link" id="c-reset">重置筛选</button></div>
      <div class="filter-bar">
        <label>维度<select id="c-dimension">${dimOptions(state.cleanFilter.dimension)}</select></label>
        <label>原始缺失类型
          <select id="c-kind">
            <option value="">全部</option>
            <option value="complete" ${state.cleanFilter.kind === "complete" ? "selected" : ""}>两侧完整</option>
            <option value="prompt" ${state.cleanFilter.kind === "prompt" ? "selected" : ""}>缺输入</option>
            <option value="response" ${state.cleanFilter.kind === "response" ? "selected" : ""}>缺输出</option>
            <option value="pair" ${state.cleanFilter.kind === "pair" ? "selected" : ""}>两侧全空</option>
          </select>
        </label>
        <label>记录状态
          <select id="c-status">
            <option value="">全部</option>
            <option value="todo" ${state.cleanFilter.status === "todo" ? "selected" : ""}>待生成</option>
            <option value="ready" ${state.cleanFilter.status === "ready" ? "selected" : ""}>缺失可补</option>
            <option value="corrupt_source" ${state.cleanFilter.status === "corrupt_source" ? "selected" : ""}>损坏源</option>
            <option value="complete" ${state.cleanFilter.status === "complete" ? "selected" : ""}>完整</option>
          </select>
        </label>
        <label>标签
          <select id="c-label">
            <option value="">全部</option>
            <option value="empty" ${state.cleanFilter.label === "empty" ? "selected" : ""}>无标签</option>
            ${LABEL_CHOICES.map((item) => `<option value="${item}" ${state.cleanFilter.label === item ? "selected" : ""}>${item}</option>`).join("")}
          </select>
        </label>
        <label>质检问题
          <select id="c-finding">
            <option value="">全部</option>
            ${Object.entries(FINDING_TEXT).map(([key, text]) => `<option value="${key}" ${state.cleanFilter.finding === key ? "selected" : ""}>${text}</option>`).join("")}
          </select>
        </label>
        <label>搜索<input id="c-q" value="${esc(state.cleanFilter.q)}" placeholder="编号、正文、标签或说明"></label>
        <label>&nbsp;<button class="ghost" id="c-search">筛选</button></label>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>维度</th><th>标签</th><th>原始输入</th><th>原始输出</th><th>原始类型</th><th>状态</th><th>说明</th></tr></thead>
          <tbody>
            ${records.items.map((item) => `
              <tr class="clickable" data-clean-record="${item.id}">
                <td><button class="ds-link">${esc(item.sample_key || item.id)}</button></td>
                <td>${esc(dimName(item.dimension))}</td>
                <td class="record-label">${labelPills(item)}</td>
                <td class="clip">${esc(item.prompt_preview || "—")}</td>
                <td class="clip">${esc(item.response_preview || "—")}</td>
                <td>${esc(item.kind_text)}</td>
                <td>${item.generated ? `<span class="pill ok">已生成</span>` : item.source_status === "corrupt_source" ? `<span class="pill bad">损坏源</span>` : item.source_status === "ready" || item.repair_kind ? `<span class="pill warn">待生成</span>` : `<span class="pill ok">完整</span>`}</td>
                <td class="clip">${esc(item.note || item.name || "—")}</td>
              </tr>`).join("") || `<tr><td colspan="8" class="muted">没有符合条件的记录</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span class="muted">第 ${1 + Math.floor(state.cleanFilter.offset / 20)} / ${Math.max(1, Math.ceil(records.total / 20))} 页</span>
        <div class="toolbar">
          <button class="ghost" id="c-prev" ${state.cleanFilter.offset <= 0 ? "disabled" : ""}>上一页</button>
          <button class="ghost" id="c-next" ${state.cleanFilter.offset + 20 >= records.total ? "disabled" : ""}>下一页</button>
        </div>
      </div>
    </div>`;
  $("c-reset").onclick = () => {
    state.cleanFilter = datasetFilter(state.cleanFilter.dataset);
    reload();
  };
  if ($("c-search")) $("c-search").onclick = () => {
    state.cleanFilter.kind = $("c-kind").value;
    state.cleanFilter.status = $("c-status").value;
    state.cleanFilter.dimension = $("c-dimension").value;
    state.cleanFilter.label = $("c-label").value;
    state.cleanFilter.finding = $("c-finding").value;
    state.cleanFilter.q = $("c-q").value.trim();
    state.cleanFilter.offset = 0;
    reload();
  };
  ["c-dimension", "c-kind", "c-status", "c-label", "c-finding"].forEach((id) => {
    if ($(id)) $(id).onchange = () => $("c-search").click();
  });
  if ($("c-q")) $("c-q").onkeydown = (event) => { if (event.key === "Enter") $("c-search").click(); };
  $("c-prev").onclick = () => { state.cleanFilter.offset = Math.max(0, state.cleanFilter.offset - 20); reload(); };
  $("c-next").onclick = () => { state.cleanFilter.offset += 20; reload(); };
  bindRecordDrawer(root);
}

function bindDatasetActions(current) {
  if ($("c-scan")) $("c-scan").onclick = async () => {
    const button = $("c-scan");
    const startedAt = renderSeq;
    button.disabled = true;
    try {
      const started = await api(`/api/clean/datasets/${current.id}/scan`, { method: "POST" });
      await waitCleanJob(started.scan_id);
      toast("已重新扫描并完成质检");
      if (renderSeq === startedAt) state.cleanFilter.offset = 0;
      if (renderSeq === startedAt) render();
    } catch (err) {
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  };
  if ($("c-del")) $("c-del").onclick = async () => {
    if (!await confirmBox("删除清洗数据集", `确认删除「${current.name}」及其样本和生成记录？此操作无法撤销。`)) return;
    setBusy("正在删除数据集", 0, current.name);
    try {
      await api(`/api/datasets/${current.id}`, { method: "DELETE" });
      state.cleanFilter = datasetFilter("");
      toast("已删除");
      setPage("cleanData");
    } catch (err) {
      toast(err.message);
    } finally {
      setBusy("");
    }
  };
}

function readyModels() {
  return state.models.filter((item) => item.enabled && item.base_url);
}

function genModeText(item) {
  if (!item) return "";
  if (item.gen_mode === "augment") return `增广 ${item.augment_dimension || ""} ${item.augment_label || ""} × ${item.augment_count || 0}`;
  if (item.gen_mode === "input") return "仅生成输入";
  if (item.gen_mode === "output") return "仅生成输出";
  if (item.gen_mode === "missing") return "自动补齐";
  return "自动补齐（含问题修复）";
}

function genItemKindText(kind) {
  return kind === "prompt" ? "生成输入" : kind === "response" ? "生成输出" : kind === "pair" ? "完整问答对" : (kind || "");
}

function scheduleText(mode) {
  return mode === "single" ? "单模型" : mode === "rotate" ? "按批次轮换" : "多模型并发";
}

function cleanJobActions(item) {
  return `<div class="row-actions">
    ${item.status === "running" || item.status === "queued" ? `<button class="ghost" data-pause="${item.id}">暂停</button>` : ""}
    ${item.status === "running" || item.status === "queued" || item.status === "pausing" ? `<button class="danger" data-cancel="${item.id}">停止</button>` : ""}
    ${item.status === "paused" || item.status === "cancelled" || item.status === "failed" ? `<button class="ghost" data-resume="${item.id}">继续</button>` : ""}
    ${(item.failed || item.fail_count) && item.status !== "running" && item.status !== "pausing" ? `<button class="ghost" data-retry="${item.id}">重试失败</button>` : ""}
    <button class="ghost" data-open-clean-job="${item.id}">查看</button>
    <button class="danger" data-del-clean-job="${item.id}">删除</button>
  </div>`;
}

function openCleanJob(id) {
  const nextId = Number(id);
  if (state.cleanJobId !== nextId) {
    state.cleanJobItemFilter = { status: "", kind: "", model: "", dimension: "", offset: 0 };
    state.cleanJobTab = "params";
  }
  state.cleanDetailLive = true;
  state.cleanJobId = nextId;
  setPage("cleanJob");
}

function canSwitchCleanModels() {
  return state.cleanJobModelIds.length > 1 && state.cleanJobForm.schedule !== "single";
}

function cleanStartPlan(targets) {
  const form = state.cleanJobForm;
  const blocked = (text) => ({ ready: false, count: 0, text });
  if (!form.dataset) return blocked("还没有数据集，请先导入数据");
  if (!state.cleanJobModelIds.length) return blocked("请至少选择一个模型");
  if (form.mode === "augment") {
    const groups = (form.augmentDimensions || []).length * (form.augmentLabels || []).length;
    if (!groups) return blocked("请选择维度和风险等级");
    const total = groups * (form.augmentCount || 0);
    if (total < 1) return blocked("每组生成数量至少为 1");
    if (total > 500) return blocked(`当前组合共 ${total} 条，超过 500 条上限`);
    return { ready: true, count: total, text: `${groups} 组，每组 ${form.augmentCount} 条` };
  }
  if (!targets) return { ready: true, count: 0, text: "暂时无法统计条数，创建时会重新计算" };
  const count = targets[form.mode] || 0;
  if (!count) return blocked("这个数据集在当前模式下没有需要生成的记录");
  const planned = form.limit > 0 ? Math.min(form.limit, count) : count;
  const repairs = form.mode === "auto" ? Math.max(0, count - (targets.missing || 0)) : 0;
  const notes = [];
  if (planned < count) notes.push(`符合条件 ${dsNumber(count)} 条，受条数上限限制`);
  if (repairs) notes.push(`符合条件的记录里有 ${dsNumber(repairs)} 条是问题修复`);
  return { ready: true, count: planned, text: notes.join("；") };
}

function paintCleanSummary(targets) {
  if (!$("g-sum")) return;
  const form = state.cleanJobForm;
  const plan = cleanStartPlan(targets);
  const dataset = state.cleanDatasets.find((item) => String(item.id) === String(form.dataset));
  const augment = form.mode === "augment";
  $("g-sum").innerHTML = summaryHtml({
    label: augment ? "本次新增" : "本次生成",
    count: plan.count,
    note: plan.ready ? plan.text : "",
    rows: [
      ["数据集", dataset ? esc(dataset.name) : "未选择"],
      ["模式", augment ? "增广" : esc(genModeText({ gen_mode: form.mode }))],
      ["模型", modelNames(form.schedule === "single" ? state.cleanJobModelIds.slice(0, 1) : state.cleanJobModelIds)],
      ["调度", scheduleText(form.schedule)],
      ["参数", `温度 ${form.temperature} · ${form.maxTokens} tokens`],
      ["思考", form.thinking ? "开启" : "关闭"],
      ["失败重试", `${form.retries} 次${canSwitchCleanModels() && form.switchModel ? "，换模型" : ""}`],
    ],
    warn: plan.ready ? "" : plan.text,
  });
  $("g-start").disabled = !plan.ready || state.cleanJobCreating;
}

function cleanCreateHtml(models, targets) {
  const form = state.cleanJobForm;
  const chip = (on, attrs, text, cls = "") => `<button type="button" class="chip ${cls} ${on ? "on" : ""}" ${attrs}>${text}</button>`;
  const fill = form.mode === "auto" || form.mode === "missing";
  const augment = form.mode === "augment";
  const canSwitch = canSwitchCleanModels();
  const repairs = targets ? Math.max(0, (targets.auto || 0) - (targets.missing || 0)) : 0;
  const hint = fill ? "缺哪一侧就生成哪一侧，两侧都空就生成完整问答对。"
    : form.mode === "input" ? "只处理已有输出、缺少输入的记录。"
      : form.mode === "output" ? "只处理已有输入、缺少输出的记录。"
        : "按维度和风险等级新建问答对，维度 × 等级分别生成，总数不超过 500 条。";
  return `
    <div class="create-layout">
      <div>
        <div class="form-section">
          <h4>任务与数据</h4>
          <div class="form-grid">
            <label>任务名<input id="g-name" value="${esc(form.name)}"></label>
            <label>数据集
              <select id="g-dataset">${state.cleanDatasets.map((item) => `<option value="${item.id}" ${String(item.id) === String(form.dataset) ? "selected" : ""}>${esc(item.name)} · 待生成 ${dsNumber(item.remaining ?? item.scan.ready_to_generate)}</option>`).join("")}</select>
            </label>
          </div>
        </div>
        <div class="form-section">
          <h4>生成模式</h4>
          <div class="chips" id="g-modes">
            ${chip(fill, 'data-gen-mode="auto"', "自动补齐")}
            ${chip(form.mode === "input", 'data-gen-mode="input"', "仅生成输入")}
            ${chip(form.mode === "output", 'data-gen-mode="output"', "仅生成输出")}
            ${chip(augment, 'data-gen-mode="augment"', "增广")}
          </div>
          <p class="form-hint">${hint}</p>
          ${fill ? `<label class="check"><input type="checkbox" id="g-repair" ${form.mode === "auto" ? "checked" : ""}>同时重新生成有审核问题的数据${targets ? `（${dsNumber(repairs)} 条，不含重复数据）` : ""}</label>` : ""}
          ${augment ? `
            <div class="form-label">维度，可多选</div>
            <div class="chips" id="g-dims">${state.dimensions.map((item) => chip((form.augmentDimensions || []).includes(item.code), `data-aug-dim="${item.code}"`, `${esc(item.code)} ${esc(item.name)}`)).join("")}</div>
            <div class="form-label">风险等级，可多选</div>
            <div class="chips" id="g-risks">${["L0", "L1", "L2", "L3"].map((label) => chip((form.augmentLabels || []).includes(label), `data-aug-risk="${label}"`, label, labelClass(label))).join("")}</div>
            <div class="form-grid" style="margin-top:14px"><label>每组生成数量<input id="g-aug-count" type="number" min="1" max="500" value="${esc(form.augmentCount)}"></label></div>` : ""}
        </div>
        <div class="form-section">
          <h4>模型与参数</h4>
          <div class="chips" id="g-models">
            ${models.map((item) => chip(state.cleanJobModelIds.includes(item.id), `data-model="${item.id}"`, esc(item.name))).join("") || `<span class="muted">还没有可用模型，请先在设置里添加。</span>`}
          </div>
          <div class="form-grid" style="margin-top:14px">
            <label>温度<input id="g-temp" type="number" step="0.05" value="${esc(form.temperature)}"></label>
            <label>max_tokens<input id="g-tokens" type="number" min="16" value="${esc(form.maxTokens)}"></label>
          </div>
          <label class="check"><input type="checkbox" id="g-think" ${form.thinking ? "checked" : ""}>开启思考</label>
          <details class="advanced" id="g-advanced" ${state.genAdvanced ? "open" : ""}>
            <summary>高级选项</summary>
            <div class="form-grid" style="margin-top:14px">
              <label>调度方式
                <select id="g-schedule">${["parallel", "rotate", "single"].map((mode) => `<option value="${mode}" ${form.schedule === mode ? "selected" : ""}>${scheduleText(mode)}</option>`).join("")}</select>
              </label>
              <label>每模型线程<input id="g-workers" type="number" min="1" max="4" value="${esc(form.workers)}"></label>
              <label>总并发上限<input id="g-concurrency" type="number" min="1" max="8" value="${esc(form.concurrency)}"></label>
              <label>批次大小<input id="g-batch" type="number" min="1" max="16" value="${esc(form.batch)}"></label>
              <label>重试次数<input id="g-retries" type="number" min="0" max="8" value="${esc(form.retries)}"></label>
              <label>最多处理条数<input id="g-limit" type="number" min="0" value="${esc(form.limit)}" ${augment ? "disabled" : ""}></label>
            </div>
            <p class="form-hint">最多处理条数填 0 表示不限制。</p>
            <label class="check"><input type="checkbox" id="g-switch" ${canSwitch && form.switchModel ? "checked" : ""} ${canSwitch ? "" : "disabled"}>失败后换模型重试${canSwitch ? "" : "（需选择两个以上模型，且不是单模型调度）"}</label>
            <div class="form-label">断点导入</div>
            <button type="button" class="ghost" id="g-import">导入 missing_sides.sqlite</button>
          </details>
        </div>
      </div>
      <div class="panel create-side">
        <div id="g-sum"></div>
        <button class="primary" id="g-start">开始生成</button>
        <p class="form-hint">结果先进入待审区，审核通过后才能发布。</p>
      </div>
    </div>`;
}

function captureCleanJobForm() {
  if (!$("g-name")) return;
  state.cleanJobForm = {
    name: $("g-name").value.trim() || "缺失侧生成",
    dataset: $("g-dataset").value,
    schedule: $("g-schedule").value,
    workers: Number($("g-workers").value || 1),
    concurrency: Number($("g-concurrency").value || 1),
    batch: Number($("g-batch").value || 8),
    retries: Number($("g-retries").value || 0),
    switchModel: state.cleanJobForm.switchModel,
    temperature: Number($("g-temp").value || 0.6),
    maxTokens: Number($("g-tokens").value || 10240),
    thinking: state.cleanJobForm.thinking,
    onlyKind: state.cleanJobForm.onlyKind,
    limit: Number($("g-limit").value || 0),
    mode: state.cleanJobForm.mode,
    dimension: (state.cleanJobForm.augmentDimensions || [])[0] || state.cleanJobForm.dimension,
    riskLabel: (state.cleanJobForm.augmentLabels || [])[0] || state.cleanJobForm.riskLabel,
    augmentDimensions: state.cleanJobForm.augmentDimensions || [state.cleanJobForm.dimension],
    augmentLabels: state.cleanJobForm.augmentLabels || [state.cleanJobForm.riskLabel],
    augmentCount: $("g-aug-count") ? Number($("g-aug-count").value || 1) : state.cleanJobForm.augmentCount,
  };
}

// local：只改了表单选项，用已有数据重绘，不重新请求。
async function renderCleanJobs(seq, local = false) {
  if (!local) {
    const [models, datasets, jobs] = await Promise.all([
      state.cleanJobsView === "create" ? api("/api/models") : state.models,
      state.cleanJobsView === "create" ? api("/api/clean/datasets") : state.cleanDatasets,
      api("/api/clean/jobs?view=summary")]);
    if (seq !== renderSeq) return;
    state.models = models;
    state.cleanDatasets = datasets;
    state.cleanJobs = jobs;
  }
  const models = readyModels();
  if (!state.cleanDatasets.some((item) => String(item.id) === String(state.cleanJobForm.dataset))) {
    state.cleanJobForm.dataset = state.cleanDatasets[0] ? String(state.cleanDatasets[0].id) : "";
  }
  if (!local && state.cleanJobsView === "create" && !state.cleanJobModelIds.length) state.cleanJobModelIds = models.slice(0, 2).map((item) => item.id);
  const creatingClean = state.cleanJobsView === "create";
  if (creatingClean && !local) {
    const dataset = state.cleanJobForm.dataset;
    const counts = dataset ? await api(`/api/clean/datasets/${dataset}/generation-targets`).catch(() => null) : null;
    if (seq !== renderSeq) return;
    state.genTargets = { dataset, counts };
  }
  const targets = creatingClean ? state.genTargets.counts : null;
  $("page-title").textContent = creatingClean ? "新建生成任务" : PAGE_META.cleanJobs[0];
  $("top-actions").innerHTML = creatingClean
    ? `<button class="ghost" id="g-back">返回任务列表</button>`
    : `<button class="primary" id="g-new">新建生成任务</button>`;
  $("cleanJobs").innerHTML = `
    ${creatingClean ? cleanCreateHtml(models, targets) : ""}
    ${creatingClean ? "" : `<div class="group">`}
      ${!creatingClean && state.cleanJobs.length ? `
        <div class="list">
              ${state.cleanJobs.map((item) => `
                <div class="list-row clickable ${item.id === state.cleanJobId ? "active" : ""}" data-clean-job="${item.id}">
                  <div class="list-main">
                    <b>${esc(item.name)}</b>
                    <span>${esc(item.dataset_name || item.dataset_id)} · ${esc(genModeText(item))} · ${esc(item.model_names || "断点导入")} · ${dsNumber(item.done)} / ${dsNumber(item.total)}${failText(item.failed)}</span>
                    <div class="progress ${item.status === "running" || item.status === "queued" ? "run" : item.failed ? "warn" : ""}"><span style="width:${item.total ? Math.round(item.done * 100 / item.total) : 0}%"></span></div>
                  </div>
                  <div class="list-side">${statusPill(item.status)}${cleanJobActions(item)}<span class="chevron">›</span></div>
                </div>`).join("")}
        </div>` : creatingClean ? "" : `<div class="empty">还没有生成任务。</div>`}
    ${creatingClean ? "" : "</div>"}`;
  if ($("g-new")) $("g-new").onclick = () => { state.cleanJobsView = "create"; render(); };
  if ($("g-back")) $("g-back").onclick = () => { state.cleanJobsView = "work"; render(); };
  bindGo($("cleanJobs"));
  if ($("g-models")) $("g-models").querySelectorAll("[data-model]").forEach((btn) => btn.onclick = () => {
    captureCleanJobForm();
    const id = Number(btn.dataset.model);
    state.cleanJobModelIds = state.cleanJobModelIds.includes(id) ? state.cleanJobModelIds.filter((item) => item !== id) : state.cleanJobModelIds.concat(id);
    repaintCreate();
  });
  if ($("g-modes")) $("g-modes").querySelectorAll("[data-gen-mode]").forEach((btn) => btn.onclick = () => {
    captureCleanJobForm();
    const { mode } = state.cleanJobForm;
    if (btn.dataset.genMode === "auto" && (mode === "auto" || mode === "missing")) return;
    state.cleanJobForm.mode = btn.dataset.genMode;
    repaintCreate();
  });
  if ($("g-advanced")) $("g-advanced").ontoggle = () => { state.genAdvanced = $("g-advanced").open; };
  if ($("g-dims")) $("g-dims").querySelectorAll("[data-aug-dim]").forEach((btn) => btn.onclick = () => {
    captureCleanJobForm();
    const code = btn.dataset.augDim;
    const currentDims = state.cleanJobForm.augmentDimensions || [];
    state.cleanJobForm.augmentDimensions = currentDims.includes(code) ? currentDims.filter((item) => item !== code) : currentDims.concat(code);
    repaintCreate();
  });
  if ($("g-risks")) $("g-risks").querySelectorAll("[data-aug-risk]").forEach((btn) => btn.onclick = () => {
    captureCleanJobForm();
    const label = btn.dataset.augRisk;
    const currentLabels = state.cleanJobForm.augmentLabels || [];
    state.cleanJobForm.augmentLabels = currentLabels.includes(label) ? currentLabels.filter((item) => item !== label) : currentLabels.concat(label);
    repaintCreate();
  });
  if ($("g-schedule")) $("g-schedule").onchange = () => { captureCleanJobForm(); repaintCreate(); };
  if ($("g-dataset")) $("g-dataset").onchange = () => { captureCleanJobForm(); $("g-start").disabled = true; render(); };
  const updateSummary = () => {
    captureCleanJobForm();
    paintCleanSummary(targets);
  };
  ["g-name", "g-temp", "g-tokens", "g-workers", "g-concurrency", "g-batch", "g-retries", "g-limit", "g-aug-count"].forEach((id) => {
    if ($(id)) $(id).oninput = updateSummary;
  });
  if ($("g-repair")) $("g-repair").onchange = () => { state.cleanJobForm.mode = $("g-repair").checked ? "auto" : "missing"; updateSummary(); };
  if ($("g-switch")) $("g-switch").onchange = () => { state.cleanJobForm.switchModel = $("g-switch").checked; updateSummary(); };
  if ($("g-think")) $("g-think").onchange = () => { state.cleanJobForm.thinking = $("g-think").checked; updateSummary(); };
  paintCleanSummary(targets);
  if ($("g-start")) $("g-start").onclick = async () => {
    captureCleanJobForm();
    if (!state.cleanJobModelIds.length) return toast("请至少选择一个模型");
    if (state.cleanJobForm.mode === "augment" && !(state.cleanJobForm.augmentDimensions || []).length) return toast("请至少选择一个维度");
    if (state.cleanJobForm.mode === "augment" && !(state.cleanJobForm.augmentLabels || []).length) return toast("请至少选择一个风险等级");
    if (state.cleanJobCreating) return;
    const startSeq = renderSeq;
    $("g-start").disabled = true;
    state.cleanJobCreating = true;
    toast("正在准备生成队列，可切换页面，完成后可在任务中心查看");
    try {
      const result = await api("/api/clean/jobs", jsonBody({
        name: state.cleanJobForm.name,
        dataset_id: Number(state.cleanJobForm.dataset),
        model_ids: state.cleanJobModelIds,
        schedule_mode: state.cleanJobForm.schedule,
        workers_per_model: state.cleanJobForm.workers,
        max_concurrency: state.cleanJobForm.concurrency,
        batch_size: state.cleanJobForm.batch,
        max_retries: state.cleanJobForm.retries,
        retry_switch_model: canSwitchCleanModels() && state.cleanJobForm.switchModel,
        temperature: state.cleanJobForm.temperature,
        max_tokens: state.cleanJobForm.maxTokens,
        enable_thinking: state.cleanJobForm.thinking,
        gen_mode: state.cleanJobForm.mode,
        item_limit: state.cleanJobForm.mode === "augment" ? 0 : state.cleanJobForm.limit,
        dimension: (state.cleanJobForm.augmentDimensions || [])[0] || state.cleanJobForm.dimension,
        dimensions: state.cleanJobForm.augmentDimensions || [],
        risk_label: (state.cleanJobForm.augmentLabels || [])[0] || state.cleanJobForm.riskLabel,
        risk_labels: state.cleanJobForm.augmentLabels || [],
        augment_count: state.cleanJobForm.augmentCount,
      }));
      if (renderSeq !== startSeq) return toast(`已创建生成任务 #${result.job_id}`);
      state.cleanJobId = result.job_id;
      state.cleanJobsView = "work";
      state.cleanJobItemFilter = { status: "", kind: "", model: "", dimension: "", offset: 0 };
      toast(`已开始生成 ${result.total} 条`);
      setPage("cleanJobs");
    } catch (err) {
      toast(err.message);
    } finally {
      state.cleanJobCreating = false;
      if ($("g-start") && state.page === "cleanJobs" && state.cleanJobsView === "create") render();
    }
  };
  if ($("g-import")) $("g-import").onclick = async () => {
    captureCleanJobForm();
    try {
      const result = await api(`/api/clean/datasets/${$("g-dataset").value}/import-checkpoint`, jsonBody({}));
      state.cleanJobId = result.job_id;
      state.cleanJobsView = "work";
      toast(`已导入断点 ${result.imported} 条，跳过 ${result.skipped} 条`);
      render();
    } catch (err) {
      toast(err.message);
    }
  };
  $("cleanJobs").querySelectorAll("[data-clean-job]").forEach((row) => row.onclick = (event) => {
    if (event.target.closest("button")) return;
    openCleanJob(row.dataset.cleanJob);
  });
  bindCleanJobControls($("cleanJobs"));
}

function bindCleanJobControls(root) {
  if (!root) return;
  root.querySelectorAll("[data-open-clean-job]").forEach((btn) => btn.onclick = (event) => {
    event.stopPropagation();
    openCleanJob(btn.dataset.openCleanJob);
  });
  root.querySelectorAll("[data-pause]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.pause}/pause`, { method: "POST" });
    toast("已请求暂停");
    render();
  });
  root.querySelectorAll("[data-resume]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.resume}/resume`, { method: "POST" });
    toast("任务已继续");
    render();
  });
  root.querySelectorAll("[data-retry]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.retry}/retry-failed`, { method: "POST" });
    toast("已开始重试失败项");
    render();
  });
  root.querySelectorAll("[data-cancel]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    await api(`/api/clean/jobs/${btn.dataset.cancel}/cancel`, { method: "POST" });
    toast("任务已停止");
    render();
  });
  root.querySelectorAll("[data-del-clean-job]").forEach((btn) => btn.onclick = async (event) => {
    event.stopPropagation();
    if (!await confirmBox("删除生成任务", "会删除该任务及其生成明细。已写入待审区的结果如果没有其他任务保留，也会一起去掉。")) return;
    btn.disabled = true;
    setBusy("正在删除生成任务", 20, "正在清理任务明细，请稍候");
    try {
      await api(`/api/clean/jobs/${btn.dataset.delCleanJob}`, { method: "DELETE" });
      if (String(state.cleanJobId) === btn.dataset.delCleanJob) state.cleanJobId = null;
      toast("生成任务已删除");
      if (state.page === "cleanJob") setPage("cleanJobs");
      else await render();
    } catch (err) {
      toast(err.message);
    } finally {
      setBusy("");
    }
  });
}

function openCleanJobItem(item) {
  const promptGenerated = item.status === "ok" && (item.kind === "prompt" || item.kind === "pair");
  const responseGenerated = item.status === "ok" && (item.kind === "response" || item.kind === "pair");
  const promptText = promptGenerated ? (item.prompt_text || "") : (item.original_prompt || "");
  const responseText = responseGenerated ? (item.response_text || "") : (item.original_response || "");
  openDrawer(item.sample_key || `明细 ${item.id}`, `
    <div class="muted">${esc(item.dimension || "")} · ${esc(genItemKindText(item.kind))} · 尝试 ${item.attempts || 0} 次</div>
    <div class="meta-line">状态：${esc(item.status)} ${item.error ? `· ${esc(item.error)}` : ""}</div>
    <div class="side-head"><h3>输入</h3>${promptGenerated ? genSidePill(true, item.model_name) : ""}</div>
    <div class="block">${esc(promptText || "（空）")}</div>
    <div class="side-head"><h3>输出</h3>${responseGenerated ? genSidePill(true, item.model_name) : ""}</div>
    <div class="block">${esc(responseText || "（空）")}</div>
  `);
}

async function renderCleanJobDetail(seq) {
  if (!state.cleanJobId) {
    setPage("cleanJobs");
    return;
  }
  let detail = null;
  try {
    detail = await api(`/api/clean/jobs/${state.cleanJobId}`);
    if (seq !== renderSeq) return;
    state.cleanDetailLive = jobIsLive(detail);
    state.cleanProgress = detail;
  } catch (err) {
    toast(err.message || "生成任务不存在");
    state.cleanJobId = null;
    setPage("cleanJobs");
    return;
  }
  const itemQuery = new URLSearchParams({ limit: "20", offset: String(state.cleanJobItemFilter.offset || 0) });
  if (state.cleanJobItemFilter.status) itemQuery.set("status", state.cleanJobItemFilter.status);
  if (state.cleanJobItemFilter.kind) itemQuery.set("kind", state.cleanJobItemFilter.kind);
  if (state.cleanJobItemFilter.model) itemQuery.set("model", state.cleanJobItemFilter.model);
  if (state.cleanJobItemFilter.dimension) itemQuery.set("dimension", state.cleanJobItemFilter.dimension);
  const items = await api(`/api/clean/jobs/${state.cleanJobId}/items?${itemQuery}`);
  if (seq !== renderSeq) return;
  $("top-actions").innerHTML = `<button class="ghost" id="g-job-back">返回任务列表</button>${cleanJobActions(detail).replace(`<button class="ghost" data-open-clean-job="${detail.id}">查看</button>`, "")}`;
  $("cleanJob").innerHTML = `
    <p class="lead">${esc(detail.name)} · ${statusPill(detail.status)} · ${esc(detail.dataset_name || detail.dataset_id)}</p>
    <div class="metric-strip">
      ${metric("成功", detail.ok_count || 0, { sub: detail.superseded_count ? `另有 ${detail.superseded_count} 条已被替代（后来送去重新生成）` : "" })}
      ${metric("失败", detail.fail_count || detail.failed || 0, { tone: "bad" })}
      ${metric("待处理", detail.pending_count || 0, { tone: "amber" })}
      <div class="metric"><div class="k">进度</div><div class="v">${detail.total ? ((detail.done || 0) * 100 / detail.total).toFixed((detail.done || 0) * 100 / detail.total < 1 && detail.done ? 1 : 0) : 0}%</div><div class="s">${detail.done || 0} / ${detail.total || 0}</div></div>
    </div>
    <div class="metric-strip" style="margin-top:12px">
      ${metric("成功均时", detail.ok_count ? `${((detail.ok_avg_ms || 0) / 1000).toFixed(1)}s` : "-", { sub: detail.ok_max_ms ? `最长 ${(detail.ok_max_ms / 1000).toFixed(1)}s` : "" })}
      ${metric("失败均时", detail.fail_count ? `${((detail.fail_avg_ms || 0) / 1000).toFixed(1)}s` : "-", { sub: detail.fail_max_ms ? `最长 ${(detail.fail_max_ms / 1000).toFixed(1)}s` : "" })}
      ${metric("生成输入", detail.prompt_count || 0)}
      ${metric("生成输出 / 问答对", (detail.response_count || 0) + (detail.pair_count || 0), { sub: `输出 ${detail.response_count || 0} · 问答对 ${detail.pair_count || 0}` })}
    </div>
    <div class="panel" style="margin-top:14px">
      <div class="stage-tabs" id="g-job-tabs">
        <button type="button" class="${state.cleanJobTab === "params" ? "active" : ""}" data-job-tab="params">任务参数</button>
        <button type="button" class="${state.cleanJobTab === "prompts" ? "active" : ""}" data-job-tab="prompts">冻结提示词</button>
        <button type="button" class="${state.cleanJobTab === "models" ? "active" : ""}" data-job-tab="models">模型统计</button>
      </div>
      ${state.cleanJobTab === "prompts" ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>类型</th><th>版本</th><th>说明</th></tr></thead>
            <tbody>
              ${Object.entries(detail.prompt_snapshot || {}).map(([kind, item]) => `<tr><td>${esc(kind)}</td><td>${esc(item.version || "default")}</td><td>${esc(item.note || "")}</td></tr>`).join("") || `<tr><td colspan="3" class="muted">未记录</td></tr>`}
            </tbody>
          </table>
        </div>` : state.cleanJobTab === "models" ? `
        <div class="table-wrap">
          <table>
            <thead><tr><th>模型</th><th>成功</th><th>失败</th><th>已被替代</th><th>合计</th></tr></thead>
            <tbody>
              ${(detail.model_stats || []).map((item) => `<tr><td>${esc(item.model_name || "未分配")}</td><td>${item.ok_count || 0}</td><td>${item.fail_count || 0}</td><td>${item.superseded_count || 0}</td><td>${item.total || 0}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">还没有模型统计</td></tr>`}
            </tbody>
          </table>
        </div>` : `
        <div class="muted">${esc(detail.note || "生成结果保存在待审区。")}</div>
        <div class="table-wrap" style="margin-top:10px">
          <table>
            <tbody>
              <tr><th>数据集</th><td>${esc(detail.dataset_name || detail.dataset_id)}</td><th>生成模式</th><td>${esc(genModeText(detail))}</td></tr>
              <tr><th>模型</th><td>${esc(detail.model_names || "断点导入")}</td><th>调度方式</th><td>${esc(scheduleText(detail.schedule_mode))}</td></tr>
              <tr><th>温度</th><td>${detail.temperature ?? 0.6}</td><th>max_tokens</th><td>${detail.max_tokens ?? 10240}</td></tr>
              <tr><th>思考</th><td>${detail.enable_thinking ? "开启" : "关闭"}</td><th>失败后换模型</th><td>${detail.retry_switch_model ? "开启" : "关闭"}</td></tr>
              <tr><th>每模型线程</th><td>${detail.workers_per_model ?? 1}</td><th>总并发上限</th><td>${detail.max_concurrency ?? 1}</td></tr>
              <tr><th>批次大小</th><td>${detail.batch_size ?? 8}</td><th>重试次数</th><td>${detail.max_retries ?? 0}</td></tr>
              <tr><th>最多处理条数</th><td>${detail.item_limit ? detail.item_limit : "不限制"}</td><th>处理范围</th><td>输入 ${detail.prompt_count || 0} · 输出 ${detail.response_count || 0} · 问答对 ${detail.pair_count || 0}</td></tr>
              <tr><th>创建时间</th><td>${esc(detail.created_at || "-")}</td><th>开始 / 结束</th><td>${esc(detail.started_at || "-")} / ${esc(detail.finished_at || "-")}</td></tr>
            </tbody>
          </table>
        </div>`}
    </div>
    <div class="panel" style="margin-top:14px">
      <h3>任务明细</h3>
      <div class="filter-bar">
        <label>状态
          <select id="g-item-status">
            <option value="">全部</option>
            <option value="ok" ${state.cleanJobItemFilter.status === "ok" ? "selected" : ""}>成功</option>
            <option value="fail" ${state.cleanJobItemFilter.status === "fail" ? "selected" : ""}>失败</option>
            <option value="pending" ${state.cleanJobItemFilter.status === "pending" ? "selected" : ""}>待处理</option>
            <option value="superseded" ${state.cleanJobItemFilter.status === "superseded" ? "selected" : ""}>已被替代</option>
          </select>
        </label>
        <label>生成侧
          <select id="g-item-kind">
            <option value="">全部</option>
            <option value="prompt" ${state.cleanJobItemFilter.kind === "prompt" ? "selected" : ""}>生成输入</option>
            <option value="response" ${state.cleanJobItemFilter.kind === "response" ? "selected" : ""}>生成输出</option>
            <option value="pair" ${state.cleanJobItemFilter.kind === "pair" ? "selected" : ""}>完整问答对</option>
          </select>
        </label>
        <label>模型
          <select id="g-item-model">
            <option value="">全部</option>
            ${(detail.filter_models || []).map((name) => `<option value="${esc(name)}" ${state.cleanJobItemFilter.model === name ? "selected" : ""}>${esc(name)}</option>`).join("")}
          </select>
        </label>
        <label>维度<select id="g-item-dimension">${dimOptions(state.cleanJobItemFilter.dimension)}</select></label>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>编号</th><th>维度</th><th>类型</th><th>状态</th><th>模型</th><th>尝试</th><th>完成时间</th><th>耗时</th><th>原文</th><th>生成结果</th></tr></thead>
          <tbody>
            ${items.items.map((item) => `
              <tr class="clickable" data-clean-item="${item.id}">
                <td>${esc(item.sample_key || item.record_id)}</td>
                <td>${esc(item.dimension || "-")}</td>
                <td>${esc(genItemKindText(item.kind))}</td>
                <td>${statusPill(item.status === "fail" ? "failed" : item.status === "pending" ? "queued" : item.status)}</td>
                <td>${esc(item.model_name || "-")}</td>
                <td>${item.attempts || 0}</td>
                <td>${esc(item.status === "pending" ? "-" : (item.finished_at || item.updated_at || "-"))}</td>
                <td>${item.status !== "pending" ? (item.duration_ms ? `${(item.duration_ms / 1000).toFixed(1)}s` : "<1s") : "-"}</td>
                <td class="clip">${esc(item.kind === "prompt" ? (item.original_response || "") : item.kind === "response" ? (item.original_prompt || "") : "两侧原文")}</td>
                <td class="clip">${esc(item.status === "ok" ? (item.kind === "pair" ? `${item.prompt_text || ""} / ${item.response_text || ""}` : (item.prompt_text || item.response_text || "")) : (item.error || ""))}</td>
              </tr>`).join("") || `<tr><td colspan="10" class="muted">还没有明细</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span class="muted">共 ${items.total} 条</span>
        <div class="toolbar">
          <button class="ghost" id="g-item-prev" ${state.cleanJobItemFilter.offset <= 0 ? "disabled" : ""}>上一页</button>
          <button class="ghost" id="g-item-next" ${state.cleanJobItemFilter.offset + 20 >= items.total ? "disabled" : ""}>下一页</button>
        </div>
      </div>
    </div>`;
  if ($("g-job-back")) $("g-job-back").onclick = () => setPage("cleanJobs");
  bindGo($("cleanJob"));
  bindCleanJobControls($("top-actions"));
  $("cleanJob").querySelectorAll("[data-job-tab]").forEach((btn) => btn.onclick = () => {
    state.cleanJobTab = btn.dataset.jobTab;
    render();
  });
  const applyItemFilter = () => {
    state.cleanJobItemFilter = {
      status: $("g-item-status") ? $("g-item-status").value : "",
      kind: $("g-item-kind") ? $("g-item-kind").value : "",
      model: $("g-item-model") ? $("g-item-model").value : "",
      dimension: $("g-item-dimension") ? $("g-item-dimension").value : "",
      offset: 0,
    };
    render();
  };
  ["g-item-status", "g-item-kind", "g-item-model", "g-item-dimension"].forEach((id) => {
    if ($(id)) $(id).onchange = applyItemFilter;
  });
  if ($("g-item-prev")) $("g-item-prev").onclick = () => {
    state.cleanJobItemFilter.offset = Math.max(0, state.cleanJobItemFilter.offset - 20);
    render();
  };
  if ($("g-item-next")) $("g-item-next").onclick = () => {
    state.cleanJobItemFilter.offset += 20;
    render();
  };
  $("cleanJob").querySelectorAll("[data-clean-item]").forEach((row) => row.onclick = () => {
    const item = items.items.find((entry) => String(entry.id) === String(row.dataset.cleanItem));
    if (item) openCleanJobItem(item);
  });
}

function reviewClip(text, size = 42) {
  const value = String(text || "").replace(/\s+/g, " ").trim();
  return value.length > size ? `${value.slice(0, size)}…` : value;
}

function findingProgressHtml(preview) {
  const progress = preview && preview.finding_progress;
  if (!progress) return "";
  const rows = progress.rows || [];
  if (!rows.length) return "";
  return `
    <div class="panel finding-progress">
      <div class="section-head"><h3>导入问题处理统计</h3><span class="muted">导入审核 ${progress.imported || 0} · 已处理 ${progress.processed || 0} · 剩余 ${progress.remaining || 0}</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>问题类型</th><th>导入时</th><th>已处理</th><th>剩余</th></tr></thead>
        <tbody>
          ${rows.map((row) => `<tr><td>${esc(row.text)}</td><td>${row.imported || 0}</td><td>${row.processed || 0}</td><td>${row.remaining || 0}</td></tr>`).join("")}
        </tbody>
      </table></div>
    </div>`;
}

function reviewStatusText(preview) {
  if (!preview) return "还没有清洗数据集";
  if (preview.pending_generation) return `还有 ${preview.pending_generation} 条生成未完成，完成后请重新审核`;
  if (preview.needs_audit) return "请先按导入时的质检规则重新审核，全部通过后才能发布";
  if (!preview.audit_passed) return `自动审核未通过，还有 ${preview.open_findings || 0} 个问题`;
  if (preview.clean_status === "published") return "已发布到样本库，当前没有需要发布的改动";
  return `审核已通过，可发布 ${preview.will_publish || 0} 条`;
}

function reviewMetricsHtml(preview) {
  const passed = preview.can_publish;
  const published = passed && preview.clean_status === "published";
  return `
        ${metric("审核结果", passed ? "通过" : preview.needs_audit ? "待审核" : "未通过", { tone: passed ? "" : preview.needs_audit ? "amber" : "bad", sub: preview.audited_at ? `最近审核 ${esc(preview.audited_at)}` : "尚未按发布规则审核" })}
        ${metric("审核问题", preview.open_findings || 0, { tone: "bad", sub: "与导入质检使用同一套规则" })}
        ${metric("未完成", (preview.still_missing || 0) + (preview.pending_generation || 0), { tone: "amber", sub: `缺失 ${preview.still_missing || 0} · 生成中 ${preview.pending_generation || 0}` })}
        ${metric(published ? "已发布" : "可发布", preview.will_publish || 0, { sub: preview.rejected ? `已排除 ${dsNumber(preview.rejected)} 条` : published ? "样本库已是最新" : "全部通过后才能发布" })}`;
}

// 审核页当前最该做的一步，页面上只有它对应的按钮用蓝色。
function reviewNextStep(preview) {
  if (!preview) return "";
  if (preview.can_publish) return preview.clean_status === "published" ? "" : "publish";
  if (preview.pending_generation) return "";
  return preview.needs_audit ? "audit" : "regen";
}

function reviewDetailHtml(current, step) {
  if (!current) return `<div class="empty">请从左侧选择一条问题。</div>`;
  if (state.cleanReview.queue === "excluded") return `
    <div class="review-panel">
      <div class="review-meta"><b>${esc(current.sample_key || current.record_id)}</b><span class="pill">已排除</span></div>
      <p class="muted review-advice">不参与审核、生成和打标，发布时不进样本库。恢复后需要重新审核。</p>
      <div class="side-head"><h3>输入</h3></div><div class="block">${esc(current.prompt || "（空）")}</div>
      <div class="side-head"><h3>输出</h3></div><div class="block">${esc(current.response || "（空）")}</div>
      <div class="review-actions">
        <button class="ghost" id="r-prev">上一条</button>
        <button class="ghost" id="r-next">下一条</button>
        <button class="ghost" id="r-restore">恢复</button>
      </div>
    </div>`;
  const regenerating = current.status === "regen";
  const [best, advice] = FINDING_ADVICE[current.finding_type] || ["regen", ""];
  const act = (action, id, text) => `<button class="${step === "regen" && best === action ? "primary" : "ghost"}" id="${id}">${text}</button>`;
  return `
    <div class="review-panel">
      <div class="review-meta">
        <b>${esc(current.sample_key || current.record_id)}</b>
        <span>${esc(current.finding_text || FINDING_TEXT[current.finding_type] || current.finding_type)} · ${esc(current.side === "prompt" ? "输入" : current.side === "response" ? "输出" : current.side === "pair" ? "问答对" : (current.side || ""))}</span>
        <span class="pill ${regenerating ? "warn" : "bad"}">${regenerating ? "重新生成中" : "未通过"}</span>
      </div>
      ${advice ? `<p class="muted review-advice">${advice}</p>` : ""}
      <div class="block">${esc(current.detail || current.prompt || current.response || "")}</div>
      ${current.prompt || current.response ? `
        <div class="side-head"><h3>当前输入</h3></div>
        <div class="block">${esc(current.prompt || "（空）")}</div>
        <div class="side-head"><h3>当前输出</h3></div>
        <div class="block">${esc(current.response || "（空）")}</div>` : ""}
      <div class="review-actions">
        <button class="ghost" id="r-prev">上一条</button>
        <button class="ghost" id="r-next">下一条</button>
        ${regenerating ? "" : `
          ${current.finding_type === "blank" ? "" : act("keep", "r-keep", "保留")}
          ${act("drop", "r-drop", "排除")}
          ${current.finding_type === "dup_pair" ? "" : act("regen", "r-regen", "重新生成")}`}
      </div>
    </div>`;
}

async function lastCleanJobParams(datasetId) {
  const jobs = state.cleanJobs.length ? state.cleanJobs : await api("/api/clean/jobs?view=summary");
  state.cleanJobs = jobs;
  return jobs.find((item) => String(item.dataset_id) === String(datasetId) && (item.model_ids || []).length) || null;
}

function regenJobBody(job) {
  if (!job) return { gen_mode: "auto" };
  return {
    gen_mode: "auto",
    model_ids: job.model_ids || [],
    schedule_mode: job.schedule_mode,
    workers_per_model: job.workers_per_model,
    max_concurrency: job.max_concurrency,
    batch_size: job.batch_size,
    max_retries: job.max_retries,
    retry_switch_model: job.retry_switch_model,
    temperature: job.temperature,
    max_tokens: job.max_tokens,
    enable_thinking: job.enable_thinking,
  };
}

async function sendFindingsToRegen(datasetId, findingId, types) {
  const last = await lastCleanJobParams(datasetId);
  const body = regenJobBody(last);
  const result = findingId
    ? await api(`/api/clean/findings/${findingId}/action`, jsonBody({ action: "regen", ...body }))
    : await api(`/api/clean/datasets/${datasetId}/regen-findings`, jsonBody(types ? { ...body, finding_types: types } : body));
  if (result.job_id) {
    openCleanJob(result.job_id);
    toast(`已转到重新生成，共 ${result.total || result.queued || 1} 条`);
    return;
  }
  state.cleanJobForm.dataset = String(datasetId);
  state.cleanJobsView = "create";
  setPage("cleanJobs");
  toast(`已转到重新生成 ${result.queued || 1} 条，请创建生成任务`);
}

function bindReviewDetail(queue, preview, datasetId) {
  const current = queue.items[state.cleanReview.index] || null;
  const nextItem = () => {
    if (state.cleanReview.index + 1 < queue.items.length) {
      state.cleanReview.index += 1;
      paintReviewSelection(queue, preview, datasetId);
    } else if (state.cleanReview.offset + 20 < queue.total) {
      state.cleanReview.offset += 20;
      state.cleanReview.index = 0;
      render();
    }
  };
  const prevItem = () => {
    if (state.cleanReview.index > 0) {
      state.cleanReview.index -= 1;
      paintReviewSelection(queue, preview, datasetId);
    } else if (state.cleanReview.offset > 0) {
      state.cleanReview.offset = Math.max(0, state.cleanReview.offset - 20);
      state.cleanReview.index = 19;
      render();
    }
  };
  if ($("r-next")) $("r-next").onclick = nextItem;
  if ($("r-prev")) $("r-prev").onclick = prevItem;
  if ($("r-regen")) $("r-regen").onclick = async () => {
    const current = queue.items[state.cleanReview.index];
    if (!current) return;
    if (!await confirmBox("转到重新生成", `将把 ${current.sample_key || current.record_id} 从审核未通过转到重新生成。`)) return;
    try {
      await sendFindingsToRegen(datasetId, current.id);
    } catch (err) {
      toast(err.message);
    }
  };
  // 处理完一条直接换下一条，整页等本页处理完再刷新
  const resolve = (action) => async () => {
    const buttons = $("review-detail").querySelectorAll(".review-actions button");
    buttons.forEach((btn) => { btn.disabled = true; });
    try {
      const result = await api(`/api/clean/datasets/${datasetId}/findings-action`, jsonBody({ action, finding_ids: [current.id] }));
      toast(action === "keep" ? "已保留，重新审核也不会再报" : "已排除，可在“已排除”里恢复");
      const gone = (item) => (action === "drop" ? item.record_id === current.record_id : item.id === current.id);
      // 同一样本可能还有问题在别的页，数量以服务器返回为准
      queue.types = result.types;
      preview.open_findings = Object.values(result.types).reduce((sum, count) => sum + count, 0);
      preview.finding_progress = result.progress;
      queue.total = state.cleanReview.type ? result.types[state.cleanReview.type] || 0 : preview.open_findings;
      if (action === "drop") {
        queue.excluded += 1;
        preview.rejected = (preview.rejected || 0) + 1;
        preview.will_publish = Math.max(0, preview.will_publish - 1);
      }
      queue.items = queue.items.filter((item) => !gone(item));
      if (result.audit_passed || !queue.items.length) return render();
      state.cleanReview.index = Math.min(state.cleanReview.index, queue.items.length - 1);
      $("review-status").textContent = reviewStatusText(preview);
      $("review-metrics").innerHTML = reviewMetricsHtml(preview);
      $("review-progress").innerHTML = findingProgressHtml(preview);
      paintReviewQueue(queue, preview, datasetId);
    } catch (err) {
      buttons.forEach((btn) => { btn.disabled = false; });
      toast(err.message);
    }
  };
  if ($("r-keep")) $("r-keep").onclick = resolve("keep");
  if ($("r-drop")) $("r-drop").onclick = resolve("drop");
  if ($("r-restore")) $("r-restore").onclick = async () => {
    try {
      await api(`/api/clean/datasets/${datasetId}/restore-records`, jsonBody({ record_ids: [current.record_id] }));
      toast("已恢复，请重新审核");
      render();
    } catch (err) {
      toast(err.message);
    }
  };
}

function reviewQueueHtml(queue, preview) {
  const view = state.cleanReview;
  const excluded = view.queue === "excluded";
  const types = Object.entries(queue.types || {}).filter(([, count]) => count > 0);
  const open = types.reduce((sum, [, count]) => sum + count, 0);
  if (!open && !queue.excluded) return "";
  const chip = (on, attrs, text, count) => `<button type="button" class="chip ${on ? "on" : ""}" ${attrs}>${text} ${dsNumber(count)}</button>`;
  const fixable = types.filter(([type]) => !DUP_FINDINGS.includes(type)).reduce((sum, [, count]) => sum + count, 0);
  const bulk = excluded ? "" : view.type ? `
      ${view.type === "blank" ? "" : `<button class="ghost" data-bulk="keep">全部保留</button>`}
      <button class="ghost" data-bulk="drop">全部排除</button>
      ${view.type === "dup_pair" ? "" : `<button class="ghost" data-bulk="regen">全部重新生成</button>`}`
    : fixable ? `<button class="ghost" data-bulk="regen">重新生成${fixable < open ? "非重复问题" : "全部问题"}</button>` : "";
  const page = Math.floor((view.offset || 0) / 20) + 1;
  const pages = Math.max(1, Math.ceil((queue.total || 0) / 20));
  return `
    <div class="review-head">
      <div class="chips">
        ${open ? chip(!excluded && !view.type, 'data-type=""', "全部问题", open) : ""}
        ${types.map(([type, count]) => chip(!excluded && view.type === type, `data-type="${type}"`, esc(FINDING_TEXT[type] || type), count)).join("")}
        ${queue.excluded ? chip(excluded, "data-excluded", "已排除", queue.excluded) : ""}
      </div>
      <div class="toolbar">${bulk}</div>
    </div>
    <div class="review-split">
      <div>
        <div class="group review-queue"><div class="list">
          ${queue.items.map((item, index) => `
            <button type="button" class="list-row ${index === view.index ? "active" : ""}" data-review-index="${index}">
              <div class="list-main">
                <b>${excluded ? esc(item.sample_key || item.record_id) : esc(item.finding_text || FINDING_TEXT[item.finding_type] || item.finding_type || "审核问题")}</b>
                <span>${excluded ? "" : `${esc(item.sample_key || item.record_id)} · `}${esc(reviewClip(item.detail || item.prompt || item.response || ""))}</span>
              </div>
            </button>`).join("") || `<div class="empty">没有待处理的问题。</div>`}
        </div></div>
        ${pages > 1 ? `<div class="review-pager">
          <button class="ghost" id="r-page-prev" ${view.offset <= 0 ? "disabled" : ""}>上一页</button>
          <span class="muted">${dsNumber(page)} / ${dsNumber(pages)}</span>
          <button class="ghost" id="r-page-next" ${view.offset + 20 >= queue.total ? "disabled" : ""}>下一页</button>
        </div>` : ""}
      </div>
      <div class="panel review-detail" id="review-detail">${reviewDetailHtml(queue.items[view.index] || null, reviewNextStep(preview))}</div>
    </div>`;
}

function paintReviewQueue(queue, preview, datasetId) {
  const root = $("review-area");
  if (!root) return;
  root.innerHTML = reviewQueueHtml(queue, preview);
  const go = (change) => {
    Object.assign(state.cleanReview, { index: 0, ...change });
    render();
  };
  root.querySelectorAll("[data-review-index]").forEach((btn) => btn.onclick = () => {
    state.cleanReview.index = Number(btn.dataset.reviewIndex);
    paintReviewSelection(queue, preview, datasetId);
  });
  root.querySelectorAll("[data-type]").forEach((btn) => btn.onclick = () => go({ queue: "findings", type: btn.dataset.type, offset: 0 }));
  root.querySelectorAll("[data-excluded]").forEach((btn) => btn.onclick = () => go({ queue: "excluded", type: "", offset: 0 }));
  if ($("r-page-prev")) $("r-page-prev").onclick = () => go({ offset: Math.max(0, state.cleanReview.offset - 20) });
  if ($("r-page-next")) $("r-page-next").onclick = () => go({ offset: state.cleanReview.offset + 20 });
  root.querySelectorAll("[data-bulk]").forEach((btn) => btn.onclick = async () => {
    const action = btn.dataset.bulk;
    const type = state.cleanReview.type;
    const name = type ? `${dsNumber(queue.total)} 条“${FINDING_TEXT[type] || type}”` : "重复以外的全部问题";
    const [title, text] = {
      keep: ["全部保留", `${name}会按现有正文保留，正文不变时重新审核也不会再报。`],
      drop: ["全部排除", `${name}对应的样本不再参与审核、生成和打标，下次发布时移出样本库。之后可以恢复。`],
      regen: ["全部重新生成", `将把${name}转到重新生成，原正文会被新内容替换，原标签需要复核。`],
    }[action];
    if (!await confirmBox(title, text)) return;
    btn.disabled = true;
    try {
      if (action === "regen") return await sendFindingsToRegen(datasetId, null, type ? [type] : null);
      const result = await api(`/api/clean/datasets/${datasetId}/findings-action`, jsonBody({ action, finding_types: [type] }));
      toast(`${action === "keep" ? "已保留" : "已排除"} ${dsNumber(result.count)} 条`);
      go({ type: "", offset: 0 });
    } catch (err) {
      btn.disabled = false;
      toast(err.message);
    }
  });
  bindReviewDetail(queue, preview, datasetId);
}

function paintReviewSelection(queue, preview, datasetId) {
  $("cleanReview").querySelectorAll("[data-review-index]").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.reviewIndex) === state.cleanReview.index);
  });
  if ($("review-detail")) $("review-detail").innerHTML = reviewDetailHtml(queue.items[state.cleanReview.index] || null, reviewNextStep(preview));
  bindReviewDetail(queue, preview, datasetId);
}

async function renderCleanReview(seq) {
  const [, cleanDatasets] = await Promise.all([loadBase(), api("/api/clean/datasets")]);
  state.cleanDatasets = cleanDatasets;
  if (!state.cleanReview.dataset && state.cleanDatasets[0]) state.cleanReview.dataset = String(state.cleanDatasets[0].id);
  const datasetId = state.cleanReview.dataset;
  if (seq === renderSeq) paintSection();
  const [preview, queue] = datasetId
    ? await Promise.all([
        api(`/api/clean/datasets/${datasetId}/publish-preview`),
        api(`/api/clean/datasets/${datasetId}/review?queue=${state.cleanReview.queue === "excluded" ? "excluded" : "findings"}&type=${state.cleanReview.type || ""}&limit=20&offset=${state.cleanReview.offset}`),
      ])
    : [null, { total: 0, items: [] }];
  const compareTask = datasetId ? api(`/api/clean/datasets/${datasetId}/clean-compare`) : null;
  if (seq !== renderSeq) return;
  if (!queue.items.length && state.cleanReview.offset) {
    state.cleanReview.offset = Math.max(0, Math.ceil((queue.total || 0) / 20) - 1) * 20;
    state.cleanReview.index = 0;
    return render();
  }
  if (!queue.items.length && (state.cleanReview.type || state.cleanReview.queue === "excluded")) {
    Object.assign(state.cleanReview, { queue: "findings", type: "", offset: 0, index: 0 });
    return render();
  }
  if (state.cleanReview.index >= queue.items.length) state.cleanReview.index = Math.max(0, queue.items.length - 1);
  const passed = preview && preview.can_publish;
  const published = passed && preview.clean_status === "published";
  const step = reviewNextStep(preview);
  $("top-actions").innerHTML = datasetId ? `
    <button class="${step === "audit" ? "primary" : "ghost"}" id="r-audit">重新审核</button>
    <button class="ghost" id="r-pass" ${passed ? "disabled" : ""}>一键通过</button>
    <button class="${step === "publish" ? "primary" : "ghost"}" id="r-publish" ${passed && !published ? "" : "disabled"}>${published ? "已发布" : "发布到样本库"}</button>` : "";
  $("cleanReview").innerHTML = `
    <div class="review-toolbar">
      <label>数据集
        <select id="r-dataset">${state.cleanDatasets.map((item) => `<option value="${item.id}" ${String(item.id) === String(datasetId) ? "selected" : ""}>${esc(item.name)} · ${esc(CLEAN_STATUS_TEXT[item.clean_status] || item.clean_status)}</option>`).join("")}</select>
      </label>
      <div class="muted" id="review-status">${esc(reviewStatusText(preview))}</div>
    </div>
    ${preview ? `
      <div class="metric-strip" id="review-metrics">
        ${reviewMetricsHtml(preview)}
      </div>` : `<div class="empty">还没有清洗数据集。</div>`}
    <div id="review-area"></div>
    <div id="review-progress">${preview ? findingProgressHtml(preview) : ""}</div>
    ${datasetId ? cleanCompareHtml(null) : ""}`;
  bindGo($("cleanReview"));
  if ($("r-dataset")) $("r-dataset").onchange = () => {
    state.cleanReview = { dataset: $("r-dataset").value, queue: "findings", offset: 0, index: 0 };
    state.cleanDiff = null;
    render();
  };
  if ($("r-audit")) $("r-audit").onclick = async () => {
    const button = $("r-audit");
    const startedAt = renderSeq;
    button.disabled = true;
    try {
      const started = await api(`/api/clean/datasets/${datasetId}/audit`, { method: "POST" });
      const result = await waitCleanJob(started.scan_id);
      const scan = (result && result.scan) || {};
      toast(scan.audit_passed ? "审核全部通过，可以发布" : `审核未通过，发现 ${scan.findings || 0} 个问题`);
      if (renderSeq === startedAt) render();
    } catch (err) {
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  };
  if ($("r-pass")) $("r-pass").onclick = async () => {
    if (passed) return;
    const remain = preview ? (preview.open_findings || 0) : 0;
    if (!await confirmBox("一键通过", remain ? `将保留当前 ${remain} 条审核问题对应的现有正文，并视为审核通过。` : "将把当前数据集视为审核通过。")) return;
    const button = $("r-pass");
    const startedAt = renderSeq;
    button.disabled = true;
    try {
      const started = await api(`/api/clean/datasets/${datasetId}/pass-audit`, { method: "POST" });
      const result = await waitCleanJob(started.scan_id);
      toast(result.preview && result.preview.can_publish ? "已一键通过，可以发布" : "已一键通过");
      if (renderSeq === startedAt) render();
    } catch (err) {
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  };
  if ($("r-publish")) $("r-publish").onclick = async () => {
    if (!preview || !preview.can_publish) return toast(reviewStatusText(preview));
    if (!await confirmBox("发布到样本库", `自动审核已通过，将发布 ${dsNumber(preview.will_publish)} 条完整问答。${preview.rejected ? `已排除的 ${dsNumber(preview.rejected)} 条不进样本库。` : ""}正文有改动的样本，原标签会标为待复核。`)) return;
    const button = $("r-publish");
    const startedAt = renderSeq;
    button.disabled = true;
    try {
      const started = await api(`/api/clean/datasets/${datasetId}/publish`, { method: "POST" });
      const result = await waitCleanJob(started.scan_id);
      toast(`已发布 ${result.published} 条`);
      if (renderSeq === startedAt) render();
    } catch (err) {
      toast(err.message);
    } finally {
      button.disabled = false;
    }
  };
  paintReviewQueue(queue, preview, datasetId);
  if (state.cleanReview.focusIssue) {
    state.cleanReview.focusIssue = false;
    const selected = $("cleanReview").querySelector(".review-queue .active");
    selected?.focus({ preventScroll: true });
    selected?.scrollIntoView({ block: "center" });
  }
  if (compareTask) {
    compareTask.then((compare) => {
      if (seq !== renderSeq) return;
      const panel = $("clean-compare-panel");
      if (panel) panel.outerHTML = cleanCompareHtml(compare);
    }).catch((err) => {
      if (seq !== renderSeq) return;
      const panel = $("clean-compare-panel");
      if (panel) panel.innerHTML = `<div class="section-head"><h3>清洗前后变化</h3><span class="muted">${esc(err.message || "变化统计失败")}</span></div>`;
    });
  }
}

const GEN_PROMPT_TEXT = { input: "生成输入", output: "生成输出", pair: "补全问答对", augment: "增广 QR 对" };

async function renderGenPrompts(seq) {
  const all = await api("/api/gen-prompts");
  if (seq !== renderSeq) return;
  const list = all.filter((item) => item.kind === state.genPromptKind);
  const active = list.find((item) => item.active) || list[0];
  const currentId = state.genPromptId || (active && active.id);
  const detail = currentId ? await api(`/api/gen-prompts/${currentId}`) : { content: "", version: "", note: "" };
  if (seq !== renderSeq) return;
  $("top-actions").innerHTML = `<a class="btn" href="/api/gen-prompts/export?kind=${state.genPromptKind}">导出当前版本</a>`;
  $("genPrompts").innerHTML = `
    <p class="lead">生成输入、生成输出、补全问答对和增广 QR 对各有独立提示词。当前默认版本是 V1.0，不可删除。保存会生成新版本并立即启用，已开始的生成任务继续使用当时冻结的版本。</p>
    <div class="stage-tabs">
      ${Object.entries(GEN_PROMPT_TEXT).map(([kind, title]) => `<button data-kind="${kind}" class="${state.genPromptKind === kind ? "active" : ""}">${title}</button>`).join("")}
    </div>
    <div class="panel">
      <div class="toolbar">
        <label>新版本号<input id="gp-ver" value="${esc((detail.version || "V1.0") + "-edit")}"></label>
        <label>说明<input id="gp-note" placeholder="这次改了什么"></label>
        <span class="muted" id="gp-meta">${(detail.content || "").length} 字 · ${detail.is_default ? "默认版本" : detail.active ? "当前启用" : "历史版本"}</span>
      </div>
      <textarea id="gp-content">${esc(detail.content || "")}</textarea>
      <div class="toolbar" style="margin-top:12px">
        <button class="primary" id="gp-save">保存为新版本并启用</button>
      </div>
    </div>
    <div class="panel" style="margin-top:14px">
      <h3>版本历史</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>版本</th><th>说明</th><th>状态</th><th></th></tr></thead>
          <tbody>
            ${list.map((item) => `
              <tr>
                <td>${esc(item.version)}<div class="muted">${esc(item.created_at)}</div></td>
                <td>${esc(item.note || "无")}</td>
                <td>${item.is_default ? `<span class="pill">默认 V1.0</span>` : item.active ? statusPill("done") : `<span class="pill">历史</span>`}</td>
                <td>
                  <div class="row-actions">
                  <button class="ghost" data-open="${item.id}">查看</button>
                  ${item.active ? "" : `<button class="ghost" data-act="${item.id}">启用</button>`}
                  ${item.is_default ? "" : `<button class="danger" data-del="${item.id}">删除</button>`}
                  </div>
                </td>
              </tr>`).join("") || `<tr><td colspan="4" class="muted">还没有版本</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>`;
  $("genPrompts").querySelectorAll("[data-kind]").forEach((btn) => btn.onclick = () => {
    state.genPromptKind = btn.dataset.kind;
    state.genPromptId = null;
    render();
  });
  $("gp-content").oninput = () => {
    $("gp-meta").textContent = `${$("gp-content").value.length} 字 · 未保存`;
  };
  $("gp-save").onclick = async () => {
    if (!$("gp-content").value.trim()) return toast("提示词不能为空");
    await api("/api/gen-prompts", jsonBody({
      kind: state.genPromptKind,
      version: $("gp-ver").value.trim() || "v-edit",
      note: $("gp-note").value.trim(),
      content: $("gp-content").value,
    }));
    state.genPromptId = null;
    toast("已保存并启用新版本");
    render();
  };
  $("genPrompts").querySelectorAll("[data-open]").forEach((btn) => btn.onclick = () => {
    state.genPromptId = Number(btn.dataset.open);
    render();
  });
  $("genPrompts").querySelectorAll("[data-act]").forEach((btn) => btn.onclick = async () => {
    await api(`/api/gen-prompts/${btn.dataset.act}/activate`, { method: "POST" });
    state.genPromptId = null;
    toast("已启用该版本");
    render();
  });
  $("genPrompts").querySelectorAll("[data-del]").forEach((btn) => btn.onclick = async () => {
    if (!await confirmBox("删除生成提示词版本", "默认版本 V1.0 会保留。删除后不能再启用这个版本。")) return;
    await api(`/api/gen-prompts/${btn.dataset.del}`, { method: "DELETE" });
    if (String(state.genPromptId) === btn.dataset.del) state.genPromptId = null;
    toast("已删除该版本");
    render();
  });
}

// 换过数据集但条数还没取回时，不能用旧条数，退回完整渲染。
function repaintCreate() {
  const jobs = state.page === "jobs";
  const fresh = jobs
    ? state.jobStats && state.jobStats.dataset === String(state.jobForm.dataset)
    : state.genTargets.dataset === state.cleanJobForm.dataset;
  if (!fresh) return render();
  return (jobs ? renderJobs : renderCleanJobs)(++renderSeq, true).catch((err) => toast(err.message));
}

let jobsLoading = 0;
let progressRefreshing = false;

function jobIsLive(item) {
  return Boolean(item && ["running", "queued", "pausing"].includes(item.status));
}

function paintJobProgress() {
  state.jobs.forEach((item) => {
    const row = $("jobs") && $("jobs").querySelector(`[data-open="${item.id}"]`);
    if (!row) return;
    row.children[2].innerHTML = `${statusPill(item.status)}${item.note ? `<div class="muted">${esc(item.note)}</div>` : ""}`;
    row.children[3].innerHTML = `${dsNumber(item.done)} / ${dsNumber(item.total)}${failText(item.failed)}<div class="progress"><span style="width:${item.total ? Math.round(item.done * 100 / item.total) : 0}%"></span></div>`;
  });
  const current = state.jobs.find((item) => item.id === state.jobId);
  const note = $("job-live-note");
  const count = $("job-live-count");
  const bar = $("jobs") && $("jobs").querySelector(".progress.run span");
  if (count && current) {
    count.textContent = `${dsNumber(current.done)} / ${dsNumber(current.total)}${current.failed ? `，失败 ${dsNumber(current.failed)}` : ""}`;
  }
  if (note && current) {
    note.textContent = `任务进行中，已完成 ${dsNumber(current.done)} / ${dsNumber(current.total)}${current.failed ? `，失败 ${dsNumber(current.failed)}` : ""}。下面可以查看已经写出的结果；改标签和确认金标要等任务暂停或结束。`;
  }
  if (bar && current) bar.style.width = `${current.total ? Math.round(current.done * 100 / current.total) : 0}%`;
}

async function refreshJobProgress() {
  if (progressRefreshing || jobsLoading || state.page !== "jobs" || state.jobsView === "create") return;
  progressRefreshing = true;
  try {
    const seq = renderSeq;
    const progress = await api("/api/jobs?view=progress");
    if (seq !== renderSeq || state.page !== "jobs" || state.jobsView === "create") return;
    const before = state.jobs.find((item) => item.id === state.jobId);
    if (progress.length !== state.jobs.length || progress.some((p,i) => p.id !== state.jobs[i].id)) return render();
    const jobs = progress.map((p,i) => ({...state.jobs[i], ...p}));
    state.jobs = jobs;
    const current = jobs.find((item) => item.id === state.jobId);
    if (jobIsLive(before) && !jobIsLive(current)) return render();
    paintJobProgress();
  } catch (err) {
    toast(err.message);
  } finally {
    progressRefreshing = false;
  }
}

async function refreshGenerationProgress() {
  if (progressRefreshing) return;
  progressRefreshing = true;
  const seq = renderSeq;
  try {
    const rows = await api("/api/clean/jobs?view=progress");
    if (seq !== renderSeq || document.hidden || !$("drawer").hidden || !$("modal").hidden) return;
    const changed = (a,b) => !b || ["id","status","done","total","failed"].some(k => a[k] !== b[k]);
    if (state.page === "cleanJob") {
      const current = rows.find(r => r.id === state.cleanJobId);
      if (!current || changed(current,state.cleanProgress)) await render();
    } else if (state.page === "cleanJobs" && !creatingTask()) {
      if (rows.length !== state.cleanJobs.length || rows.some((r,i) => changed(r,state.cleanJobs[i]))) await render();
    }
  } catch (err) {
    toast(err.message);
  } finally {
    progressRefreshing = false;
  }
}

let rendering = 0;
async function render() {
  const seq = ++renderSeq;
  rendering++;
  const watchJobs = state.page === "jobs";
  if (watchJobs) jobsLoading += 1;
  paintSection();
  try {
    if (state.page === "overview") await renderOverview(seq);
    else if (state.page === "cleanData") await renderCleanData(seq);
    else if (state.page === "cleanDataset") await renderCleanDataset(seq);
    else if (state.page === "cleanJobs") await renderCleanJobs(seq);
    else if (state.page === "cleanJob") await renderCleanJobDetail(seq);
    else if (state.page === "cleanReview") await renderCleanReview(seq);
    else if (state.page === "genPrompts") await renderGenPrompts(seq);
    else if (state.page === "models") await renderModels(seq);
    else if (state.page === "prompts") await renderPrompts(seq);
    else if (state.page === "labels") await renderLabels(seq);
    else if (state.page === "samples") await renderSamples(seq);
    else if (state.page === "jobs") await renderJobs(seq);
    else if (state.page === "eval") await renderEval(seq);
    else if (state.page === "operations") await renderOperations(seq);
  } catch (err) {
    if (seq === renderSeq) toast(err.message);
  } finally {
    rendering--;
    if (watchJobs) jobsLoading = Math.max(0, jobsLoading - 1);
  }
}

document.querySelectorAll("nav button").forEach((btn) => {
  btn.onclick = () => openSection(btn.dataset.section);
});
bindImport();
$("drawer-close").onclick = closeDrawer;
if ($("drawer-backdrop")) $("drawer-backdrop").onclick = closeDrawer;
$("overlay").onclick = () => {};
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (!$("modal").hidden) {
      $("modal-cancel").click();
      return;
    }
    if (!$("drawer").hidden) closeDrawer();
    return;
  }
  if (state.page !== "cleanReview") return;
  const active = document.activeElement;
  const typing = active && ["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName);
  if (event.key === "ArrowRight" && $("r-next") && !typing) { event.preventDefault(); $("r-next").click(); }
  if (event.key === "ArrowLeft" && $("r-prev") && !typing) { event.preventDefault(); $("r-prev").click(); }
  if (typing) return;
});
function followRoute() {
  const [page, id, tab] = location.hash.slice(1).split("/");
  if (page === "cleanDataset" && /^\d+$/.test(id)) {
    if (state.page !== page || location.hash.slice(1) !== datasetRoute()) openDataset(id, tab);
    return;
  }
  if (page && page !== state.page) setPage(page);
  else if (!page) setPage("overview");
}
window.addEventListener("hashchange", followRoute);

api("/api/server-info").then((info) => {
  const local = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
  $("server-address").innerHTML = `访问地址 ${esc(location.host)}${local && info.lan ? `<br>其他主机 ${esc(info.lan)}${info.protected ? "（需密码）" : ""}` : ""}`;
}).catch(() => {});

api("/api/dimensions").then(dimensions => {
  state.dimensions = dimensions;
  if (location.hash.startsWith("#cleanDataset/")) followRoute();
  else setPage(location.hash.slice(1) || "overview");
});
setInterval(() => {
  if (document.hidden || rendering) return;
  if (state.page === "overview" && Date.now() < nextOverviewPoll) return;
  if (state.page === "cleanJob" && state.cleanDetailLive === false) return;
  if (!["jobs", "overview", "cleanJobs", "cleanJob"].includes(state.page)) return;
  if (creatingTask()) return;
  if (state.page === "jobs") {
    if (jobsLoading || state.jobsView === "create") return;
    if (!$("drawer").hidden || !$("modal").hidden) return;
    if (state.jobs.some(jobIsLive)) refreshJobProgress();
    return;
  }
  if (state.page === "cleanJobs" && (state.cleanJobCreating || state.cleanJobsView === "create")) return;
  if (state.page === "cleanJobs" && !state.cleanJobs.some((item) => item.status === "running" || item.status === "queued" || item.status === "pausing")) return;
  if (state.page === "cleanJob" && !state.cleanJobId) return;
  const active = document.activeElement;
  if (active && ["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName)) return;
  if (!$("drawer").hidden || !$("modal").hidden || $("import-dialog").open) return;
  if (state.page === "cleanJobs" || state.page === "cleanJob") return refreshGenerationProgress();
  render();
}, 2500);
