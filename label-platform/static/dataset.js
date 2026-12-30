const datasetTabs = { overview: "概况", issues: "问题", samples: "样本", distribution: "分布" };
const dsNumber = (value) => Number(value || 0).toLocaleString("zh-CN");

function datasetFilter(id, { kind = "", status = "", finding = "" } = {}) {
  return { dataset: String(id), kind, status, finding, dimension: "", label: "", review: "", q: "", offset: 0 };
}

function datasetRoute() {
  const id = state.cleanFilter.dataset;
  return id ? `cleanDataset/${id}/${state.datasetTab}` : "cleanDataset";
}

function openDataset(id, tab = "overview") {
  if (state.cleanFilter.dataset !== String(id) || state.page === "cleanData") {
    state.cleanFilter = datasetFilter(id);
  }
  state.datasetTab = Object.hasOwn(datasetTabs, tab) ? tab : "overview";
  setPage("cleanDataset");
}

// 流程只推荐下一步。未发布的数据仍能从菜单发起标注，沿用原有确认流程。
function datasetWorkflow(dataset, generation, labeling) {
  const { scan, clean_status: status } = dataset;
  const active = (job) => ["running", "queued", "pausing", "paused"].includes(job.status);
  const running = generation.find(active);
  const labelJob = labeling.find(active) || labeling[0];
  const approved = !scan.needs_audit && scan.audit_passed && !scan.findings;
  let stage = 2, action = "review", title = "前往审核";
  if (status === "imported") {
    stage = 0;
    action = "scan";
    title = "扫描数据集";
  } else if (running) {
    stage = 1;
    action = "job";
    title = "查看生成任务";
  } else if (dataset.remaining) {
    stage = 1;
    action = "generate";
    title = "新建生成任务";
  } else if (approved && status === "published") {
    stage = labelJob?.status === "done" ? 5 : 4;
    action = labelJob ? "labelJob" : "label";
    title = labelJob ? "查看标注任务" : "新建标注任务";
  } else if (approved) {
    stage = 3;
    title = "前往发布";
  } else if (scan.findings) {
    title = "处理审核问题";
  }
  const steps = [
    ["导入", `${dsNumber(dataset.record_count)} 条样本`],
    ["生成", running ? STATUS_TEXT[running.status] : dataset.remaining ? `待生成 ${dsNumber(dataset.remaining)}` : "无需补齐"],
    ["审核", scan.findings ? `${dsNumber(scan.findings)} 个问题` : approved ? "已通过" : "待审核"],
    ["发布", status === "published" ? "已发布" : status === "stale" ? "有新改动" : "未发布"],
    ["标注", labelJob ? STATUS_TEXT[labelJob.status] || labelJob.status : "未开始"],
  ];
  if (!running && !dataset.remaining && generation.length) steps[1][1] = "已处理";
  return { stage, title, action, steps, running, labelJob };
}

function datasetSteps({ steps, stage }) {
  return `<ol class="ds-steps" aria-label="数据集流程">${steps.map(([name, text], idx) => `
    <li class="${idx < stage ? "done" : idx === stage ? "current" : ""}" ${idx === stage ? 'aria-current="step"' : ""}>
      <span class="ds-node" aria-hidden="true">${idx < stage ? `<svg viewBox="0 0 16 16"><path d="m3.5 8 3 3 6-6"/></svg>` : ""}</span>
      <div><strong>${name}</strong><small>${esc(text)}</small></div>
    </li>`).join("")}</ol>`;
}

function datasetOverview(current, jobs) {
  const s = current.scan;
  const fraction = s.total ? (100 * s.complete / s.total) : 0;
  const stat = (label, count, attrs) => `
    <button class="ds-stat" ${attrs}><span>${label}</span><b${count ? "" : ' class="ds-zero"'}>${dsNumber(count)}</b><span class="chevron">›</span></button>`;
  return `
    <div class="ds-grid">
      <section class="panel">
        <div class="section-head"><h3>原始数据构成</h3><button class="ds-link" data-all-samples>全部样本 ›</button></div>
        <div class="ds-composition">
          <div class="ds-ring" style="--rate:${fraction}%">
            <b>${s.total ? `${fraction.toFixed(2)}%` : "—"}</b><small>原始完整率</small>
          </div>
          <div>
            ${stat("完整问答", s.complete, 'data-kind="complete"')}
            ${stat("缺输入", s.missing_prompt, 'data-kind="prompt"')}
            ${stat("缺输出", s.missing_response, 'data-kind="response"')}
            ${stat("两侧全空", s.pair, 'data-kind="pair"')}
          </div>
        </div>
      </section>
      <section class="panel">
        <div class="section-head"><h3>清洗与质检</h3><button class="ds-link" data-action="review">审核发布 ›</button></div>
        <div class="ds-clean">
          <div><small>自动清洗</small><b>${dsNumber(s.dialog_cleaned)}</b></div>
          <div><small>导入拦截</small><b>${dsNumber(s.rejected)}</b></div>
        </div>
        ${stat("待生成", current.remaining, 'data-status="todo"')}
        ${stat("损坏源", s.corrupt_source, 'data-status="corrupt_source"')}
        ${stat("待处理问题", s.findings, 'data-view="issues"')}
      </section>
    </div>
    <section class="panel ds-tasks">
      <div class="section-head"><h3>最近任务</h3><span class="muted">生成 ${jobs.filter(j => j.generation).length} · 标注 ${jobs.filter(j => !j.generation).length}</span></div>
      ${jobs.slice(0, 5).map(({ job, generation }) => `
        <button class="ds-task" ${generation ? "data-generation" : "data-labeling"}="${job.id}">
          <span class="ds-type">${generation ? "生成" : "标注"}</span>
          <b>${esc(job.name)}</b>
          <small>${esc(job.created_at)}</small>
          <span>${dsNumber(job.done)} / ${dsNumber(job.total)}</span>
          ${statusPill(job.status)}<span class="chevron">›</span>
        </button>`).join("") || `<p class="muted">这个数据集还没有生成或标注任务。</p>`}
    </section>`;
}

function datasetPager(offset, total) {
  if (total <= 20 && !offset) return "";
  return `<div class="pager">
    <span>第 ${offset / 20 + 1} / ${Math.max(1, Math.ceil(total / 20))} 页</span>
    <div class="toolbar"><button class="ghost" data-offset="${offset - 20}" ${offset ? "" : "disabled"}>上一页</button>
    <button class="ghost" data-offset="${offset + 20}" ${offset + 20 >= total ? "disabled" : ""}>下一页</button></div>
  </div>`;
}

function datasetIssues(queue, preview, offset) {
  return `<section class="panel ds-issues">
    <div class="section-head"><h3>待处理问题 · ${dsNumber(queue.total)}</h3><button class="ds-link" data-action="review">审核发布 ›</button></div>
    ${queue.items.map((item, index) => `
      <button class="ds-issue" data-issue="${index}">
        <span class="pill warn">${esc(item.finding_text || item.finding_type)}</span>
        <b>${esc(item.sample_key || item.record_id)}</b>
        <span>${esc(item.status === "regen" ? "已送去生成" : item.detail)}</span><span class="chevron">›</span>
      </button>`).join("") || `<p class="muted">${offset ? "本页已无问题，请返回上一页。" : preview.needs_audit ? "暂无待处理问题，正文变更后需重新审核。" : "当前没有待处理的审核问题。"}</p>`}
    ${datasetPager(offset, queue.total)}
  </section>${findingProgressHtml(preview)}`;
}

async function renderCleanDataset(seq) {
  const root = $("cleanDataset");
  const currentRequest = () => seq === renderSeq && state.page === "cleanDataset";
  $("top-actions").replaceChildren();
  root.innerHTML = `<div class="skeleton" role="status" aria-label="正在加载数据集"><div></div><div></div></div>`;
  let datasets, generationJobs, labelJobs;
  try {
    [datasets, generationJobs, labelJobs] = await Promise.all([
      api("/api/clean/datasets"), api("/api/clean/jobs?view=summary"), api("/api/jobs"),
    ]);
  } catch (err) {
    if (!currentRequest()) return;
    root.innerHTML = `<div class="panel" role="alert">${esc(err.message)} <button class="ghost">重试</button></div>`;
    root.querySelector("button").onclick = render;
    return;
  }
  if (!currentRequest()) return;
  state.cleanDatasets = datasets;
  state.cleanJobs = generationJobs;
  const id = state.cleanFilter.dataset || String(datasets[0]?.id || "");
  const current = datasets.find(item => String(item.id) === id);
  if (!current) {
    toast("未找到该数据集");
    setPage("cleanData");
    return;
  }
  state.cleanFilter.dataset = id;
  const base = `/api/clean/datasets/${id}`;
  const belongs = item => String(item.dataset_id) === id;
  const generation = generationJobs.filter(belongs);
  const labeling = labelJobs.filter(belongs);
  const flow = datasetWorkflow(current, generation, labeling);
  const jobs = [
    ...generation.map(job => ({ job, generation: true })),
    ...labeling.map(job => ({ job, generation: false })),
  ].sort((a, b) => (b.job.created_at || "").localeCompare(a.job.created_at || ""));
  $("page-title").textContent = current.name;
  document.title = `${current.name} · GenShield`;
  $("top-actions").innerHTML = `
    <button class="ghost" id="c-back">返回列表</button>
    <details class="ds-menu">
      <summary aria-label="更多操作" title="更多操作">•••</summary>
      <div>
        <button id="ds-refresh-menu">刷新数据</button>
        <button id="c-scan" ${flow.running ? "disabled" : ""}>重新扫描</button>
        <button data-action="review">审核发布</button>
        ${flow.action === "generate" || flow.running ? "" : `<button data-action="generate">新建生成任务</button>`}
        ${flow.action === "label" ? "" : `<button data-action="label">新建标注任务</button>`}
        <button id="c-del" ${flow.running ? "disabled" : ""}>删除数据集</button>
      </div>
    </details>
    <button class="primary" id="ds-next" data-action="${flow.action}">${flow.title}</button>`;
  root.innerHTML = `
    <div class="ds-meta">${cleanStatusPill(current.clean_status)}<span>共 ${dsNumber(current.record_count)} 条</span>
      <span>${current.scanned_at ? `最近扫描 ${esc(current.scanned_at)}` : "尚未扫描"}</span>
      <button class="ds-link" id="ds-refresh">刷新</button>
    </div>
    ${datasetSteps(flow)}
    <div class="ds-tabs" aria-label="数据集视图">${Object.entries(datasetTabs).map(([key, label]) =>
      `<button data-tab="${key}">${label}${key === "issues" && current.scan.findings ? `<span>${dsNumber(current.scan.findings)}</span>` : ""}</button>`).join("")}</div>
    <div id="ds-body"></div>`;
  const menu = $("top-actions").querySelector(".ds-menu");
  menu.onkeydown = event => {
    if (event.key === "Escape") {
      menu.open = false;
      menu.querySelector("summary").focus();
    }
  };
  menu.onfocusout = () => setTimeout(() => {
    if (!menu.contains(document.activeElement)) menu.open = false;
  }, 0);
  $("c-back").onclick = () => setPage("cleanData");
  $("ds-refresh-menu").onclick = $("ds-refresh").onclick = () => render();
  bindDatasetActions(current);
  const act = action => action === "scan" ? $("c-scan").click() : startDatasetAction(id, flow, action);
  $("top-actions").querySelectorAll("[data-action]").forEach(btn => btn.onclick = () => act(btn.dataset.action));
  menu.querySelector("div").addEventListener("click", () => { menu.open = false; });

  const body = $("ds-body");
  let request = 0, offset = 0, distribution, preview;
  async function show(tab) {
    const token = ++request;
    const live = () => currentRequest() && token === request;
    state.datasetTab = tab;
    history.replaceState(null, "", `#${datasetRoute()}`);
    root.querySelectorAll("[data-tab]").forEach(btn => btn.setAttribute("aria-pressed", String(btn.dataset.tab === tab)));
    body.innerHTML = `<div class="panel empty" role="status">正在加载${datasetTabs[tab]}…</div>`;
    try {
      if (tab === "overview") {
        body.innerHTML = datasetOverview(current, jobs);
      } else if (tab === "samples") {
        const { dataset, ...filter } = state.cleanFilter;
        const query = new URLSearchParams({ limit: "20" });
        for (const [key, value] of Object.entries(filter)) if (value) query.set(key, value);
        const records = await api(`${base}/records?${query}`);
        if (!live()) return;
        renderDatasetSamples(body, records, () => show("samples"));
      } else if (tab === "issues") {
        const [queue, progress] = await Promise.all([
          api(`${base}/review?queue=findings&limit=20&offset=${offset}`),
          preview || api(`${base}/publish-preview`),
        ]);
        if (!live()) return;
        preview = progress;
        body.innerHTML = datasetIssues(queue, preview, offset);
      } else {
        distribution ??= await api(`${base}/distribution`);
        if (live()) body.innerHTML = distributionHtml(distribution);
      }
    } catch (err) {
      if (!live()) return;
      body.innerHTML = `<div class="panel" role="alert">${esc(err.message)} <button class="ghost" data-view="${tab}">重试</button></div>`;
    }
  }
  root.onclick = event => {
    const btn = event.target.closest("button");
    if (!btn || !currentRequest()) return;
    const data = btn.dataset;
    if (data.tab || data.view) show(data.tab || data.view);
    else if (data.kind || data.status || data.allSamples !== undefined) {
      state.cleanFilter = datasetFilter(id, data);
      show("samples");
    } else if (data.action) act(data.action);
    else if (data.generation) openCleanJob(data.generation);
    else if (data.labeling) openJobQueue(data.labeling);
    else if (data.offset !== undefined) {
      offset = Number(data.offset);
      show("issues");
    } else if (data.issue !== undefined) {
      state.cleanReview = { dataset: id, queue: "findings", index: Number(data.issue), offset, focusIssue: true };
      setPage("cleanReview");
    }
  };
  show(state.datasetTab);
}
