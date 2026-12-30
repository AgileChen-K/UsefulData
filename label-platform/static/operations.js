// Operations uses the same navigation, table styles and drawer as the sample library.
const operationNames = {
  label: "打标", generate: "生成", probe: "测试", import: "样本导入",
  clean_import: "清洗导入", scan: "扫描", pass: "审核", publish: "发布",
};

async function renderOperations(seq) {
  const { tasks, usage, usage_age, refreshing, usage_failed } = await api("/api/operations?view=live");
  if (seq !== renderSeq) return;
  if (refreshing) setTimeout(() => {
    if (seq === renderSeq && state.page === "operations" && !document.hidden) render();
  }, 1500);
  const total = key => usage.reduce((sum, row) => sum + (row[key] || 0), 0);
  const amount = n => n == null ? "—" : dsNumber(n);
  const rows = tasks.map(t => {
    const action = ["label", "generate"].includes(t.kind) ? "详情" : t.status === "failed" ? "重试" : "";
    return `<tr>
      <td>${operationNames[t.kind]} #${t.id}</td>
      <td>${esc(t.name)}${t.error ? `<div class="bad-text">${esc(t.error)}</div>` : ""}</td>
      <td>${statusPill(t.status)}</td>
      <td>${amount(t.done)} / ${t.total ? amount(t.total) : "—"}</td>
      <td>${amount(t.failed)}</td><td>${amount(t.calls)}</td><td>${amount(t.tokens)}</td>
      <td>${esc(t.created_at)}</td>
      <td>${action ? `<button class="ds-link" data-action="${t.kind}" data-id="${t.id}">${action}</button>` : ""}</td>
    </tr>`;
  });
  $("top-actions").innerHTML = '<button class="ghost" id="refresh-operations">刷新</button>';
  $("refresh-operations").onclick = () => render();
  $("operations").innerHTML = `
    <div class="panel">
      <div class="section-head"><h3>近期任务</h3><span class="muted">执行中优先 · 最多 100 条 · 时间为 UTC</span></div>
      <div class="table-wrap"><table>
        <thead><tr><th>类型</th><th>名称</th><th>状态</th><th>完成 / 总量</th><th>失败</th><th>调用</th><th>Token</th><th>创建时间</th><th></th></tr></thead>
        <tbody>${rows.join("") || '<tr><td colspan="9" class="muted">还没有任务</td></tr>'}</tbody>
      </table></div>
    </div>
    <div class="panel" style="margin-top:14px">
      <h3>模型用量 · 近 24 小时</h3>
      <p class="muted">${usage_failed ? "统计刷新失败，请稍后刷新。" : ""}${usage_age == null ? "" : `用量统计更新于 ${usage_age} 秒前`}${refreshing ? " 正在统计…" : ""}</p>
      ${usage_age === null ? "" : `
      <div class="metric-strip">
        ${metric("请求次数", total("calls"), {sub:"包含重试和接口测试"})}
        ${metric("失败请求", total("failed"), {tone:"bad"})}
        ${metric("已上报 Token", total("tokens"))}
        ${metric("未上报用量", total("missing"), {sub:"按请求次数统计"})}
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>模型</th><th>类型</th><th>请求</th><th>失败</th><th>输入 Token</th><th>输出 Token</th><th>总 Token</th><th>平均耗时</th><th>P95 耗时</th></tr></thead>
        <tbody>${usage.map(r => `<tr><td>${esc(r.model_name)}</td><td>${operationNames[r.kind]}</td>
          <td>${amount(r.calls)}</td><td>${amount(r.failed)}</td><td>${amount(r.inputs)}</td><td>${amount(r.outputs)}</td>
          <td>${amount(r.tokens)}</td><td>${amount(r.mean_ms)} ms</td><td>${amount(r.p95_ms)} ms</td></tr>`).join("") ||
          '<tr><td colspan="9" class="muted">过去 24 小时没有模型调用</td></tr>'}</tbody>
      </table></div>`}
    </div>`;
  $("operations").querySelectorAll("[data-action]").forEach(button => {
    button.onclick = async () => {
      const { action, id } = button.dataset;
      if (action === "label") return openJobQueue(id);
      if (action === "generate") return openCleanJob(id);
      button.disabled = true;
      try {
        await api("/api/operations/retry", jsonBody({id}));
        await render();
      } catch (err) {
        toast(err.message);
      } finally {
        button.disabled = false;
      }
    };
  });
}

function openVersions() {
  if (!state.datasets.length) return toast("请先导入数据集");
  openDrawer("样本版本", `
    <label>数据集<select id="version-dataset">${state.datasets.map(d =>
      `<option value="${d.id}">${esc(d.name)} (#${d.id})</option>`).join("")}</select></label>
    <p class="muted">每次审核发布都会保存样本快照。快照含样本正文和原标签，不包含任务金标。导出格式为 JSONL。</p>
    <div class="toolbar"><input id="version-note" placeholder="版本说明（选填）" maxlength="200"><button id="save-version">保存快照</button></div>
    <div id="version-history"></div>`);
  const select = $("version-dataset"), save = $("save-version"), list = $("version-history");
  if (state.sampleFilter.dataset) select.value = state.sampleFilter.dataset;
  async function reload() {
    const dataset = select.value;
    list.textContent = "正在读取…";
    try {
      const versions = await api(`/api/versions?dataset_id=${dataset}`);
      if (dataset !== select.value) return;
      const options = versions.map(v => `<option value="${v.id}">V${v.version}</option>`).join("");
      list.innerHTML = `${versions.length > 1 ? `
        <div class="toolbar"><select aria-label="原版本" id="old-version">${options}</select> → <select aria-label="目标版本" id="new-version">${options}</select>
        <button id="diff-version" class="ghost">比较</button></div><p id="version-changes"></p>` : ""}
        ${versions.map(v => `<div class="manage-row"><div><b>V${v.version} · ${esc(v.note)}</b>
          <span>${dsNumber(v.sample_count)} 条 · ${esc(v.created_at.slice(0,19))} UTC</span></div>
          <a class="btn ghost" href="/api/versions/export?id=${v.id}">导出</a></div>`).join("") ||
          '<p class="muted">还没有保存过此数据集的样本版本。</p>'}`;
      if (versions.length < 2) return;
      $("old-version").selectedIndex = 1;
      $("diff-version").onclick = async () => {
        const target = $("version-changes");
        try {
          const diff = await api(`/api/versions/compare?a=${$("old-version").value}&b=${$("new-version").value}`);
          target.textContent = `新增 ${diff.added} · 移除 ${diff.removed} · 修改 ${diff.changed} · 未变 ${diff.unchanged}`;
        } catch (err) { target.textContent = err.message; }
      };
    } catch (err) { list.textContent = err.message; }
  }
  select.onchange = reload;
  save.onclick = async () => {
    save.disabled = select.disabled = true;
    try {
      await api("/api/versions", jsonBody({dataset_id:select.value, note:$("version-note").value}));
      $("version-note").value = "";
      await reload();
    } catch (err) { toast(err.message); }
    finally { save.disabled = select.disabled = false; }
  };
  reload();
}

function qualityReport(profile) {
  const counts = data => Object.entries(data).map(([name,n]) => `${esc(name)} ${dsNumber(n)}`).join(" · ") || "—";
  const fields = {input:"输入", output:"输出", joint:"联合", prompt:"输入", response:"输出"};
  const lines = data => Object.entries(data).map(([key,value]) => `<p>${fields[key]} · ${counts(value)}</p>`).join("");
  const categories = {email:"电子邮箱", phone:"中国大陆手机号", identity:"居民身份证号"};
  return `<h3>训练集概况 · ${dsNumber(profile.total)} 条</h3>
    <p>有来源或原始记录 ${dsNumber(profile.sourced)} 条 · 含生成内容 ${dsNumber(profile.generated)} 条</p>
    <details><summary>原标签分布</summary>${lines(profile.labels)}</details>
    <details><summary>正文长度分布（字符）</summary>${lines(profile.lengths)}</details>
    <h3>疑似个人信息</h3>
    <p class="muted">仅按格式提示，存在漏报和误报。每类最多展示 20 个样本 ID，导出不会自动脱敏。</p>
    ${Object.entries(profile.hits).map(([key,r]) => `<p>${categories[key]} · ${r.count} 条 ${r.ids.map(id => `#${id}`).join(" ")}</p>`).join("")}`;
}
