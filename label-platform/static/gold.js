// 金标确认：模型结果先是候选标签，按维度和等级抽检达标后整组确认。
const goldView = { threshold: 95, count: 20 };

function originalLabel(label, stale) {
  return `${labelPill(label)}${stale ? ` <span class="pill warn" title="正文已重新生成或改写，原标签不一定适用，不计入一致率">待复核</span>` : ""}`;
}

function goldLabel(gold, status) {
  if (gold) return labelPill(gold);
  return `<span class="muted">${status === "ok" ? "未确认" : "无"}</span>`;
}

function goldCell(item) {
  const sides = ["input", "output", "joint"].filter((side) => item[`${side}_status`]);
  const golds = sides.map((side) => item[`gold_${side}_label`]).filter(Boolean);
  const outdated = item.text_outdated ? ` <span class="pill warn" title="打标之后正文又更新过，需要重新打标">正文已更新</span>` : "";
  return `${golds.length ? golds.map(labelPill).join(" ") : `<span class="muted">未确认</span>`}${outdated}`;
}

function goldState(group) {
  if (!group.waiting) return { text: "已确认", tone: "ok", action: group.confirmed > group.manual ? "revoke" : "" };
  if (group.pending) return { text: `还有 ${group.pending} 条没看`, tone: "warn", action: "check" };
  if (group.checked < group.need) return { text: group.checked ? "抽检数不够" : "未抽检", tone: "", action: "draw" };
  if (group.rate < goldView.threshold) return { text: "未达标", tone: "bad", action: "draw" };
  return { text: "已达标", tone: "ok", action: "confirm" };
}

function goldPanelHtml(gold, { readonly = false } = {}) {
  const { groups, summary } = gold;
  const ready = groups.filter((group) => goldState(group).action === "confirm").length;
  const undrawn = groups.some((group) => group.waiting && !group.drawn);
  const buttons = { check: "继续抽检", draw: "抽检", confirm: "确认", revoke: "撤回" };
  return `
    <div class="section-head"><h3>金标确认</h3><span class="muted">已确认 ${dsNumber(summary.confirmed)} / ${dsNumber(summary.candidates)} 个标签</span></div>
    <p class="muted gold-lead">${readonly ? "任务进行中，这里只显示当前候选标签概况。抽检和确认要等任务暂停或结束。" : "模型结果先作为候选标签。每组随机抽检，看完并达标后整组确认为训练金标。人工改过的标签直接算金标。"}</p>
    ${groups.length ? `
      ${readonly ? "" : `<div class="toolbar gold-tools">
        <label>达标线<select id="gold-threshold">${[90, 95, 98, 100].map((n) => `<option value="${n}" ${n === goldView.threshold ? "selected" : ""}>正确率 ${n}%</option>`).join("")}</select></label>
        <label>每组抽检<select id="gold-count">${[10, 20, 50, 100].map((n) => `<option value="${n}" ${n === goldView.count ? "selected" : ""}>${n} 条</option>`).join("")}</select></label>
        ${undrawn ? `<button class="ghost" data-gold="draw-all">全部分组抽检</button>` : ""}
        ${ready ? `<button class="ghost" data-gold="confirm-all">确认达标的 ${ready} 组</button>` : ""}
      </div>`}
      <div class="table-wrap">
        <table>
          <thead><tr><th>维度</th><th>标签</th><th>候选</th><th>已确认</th><th>抽检</th><th>正确率</th><th>状态</th><th></th></tr></thead>
          <tbody>${groups.map((group, index) => {
            const { text, tone, action } = goldState(group);
            const again = action === "draw" && group.checked ? "再抽一批" : buttons[action];
            return `<tr>
              <td>${esc(dimName(group.dimension))}</td>
              <td>${labelPill(group.label)}</td>
              <td>${dsNumber(group.total)}</td>
              <td>${dsNumber(group.confirmed)}</td>
              <td>${group.checked} / ${group.drawn}</td>
              <td>${group.checked ? `${group.rate}%` : "-"}</td>
              <td><span class="pill ${tone}">${text}</span></td>
              <td><div class="row-actions">${!readonly && action ? `<button class="ghost" data-gold="${action}" data-group="${index}">${again}</button>` : ""}</div></td>
            </tr>`;
          }).join("")}</tbody>
        </table>
      </div>` : `<div class="empty">还没有可以确认的打标结果。</div>`}`;
}

async function refreshGold(detail) {
  const gold = await api(`/api/jobs/${detail.job.id}/gold`);
  if (!$("gold-panel") || state.jobId !== detail.job.id) return;
  $("gold-panel").innerHTML = goldPanelHtml(gold);
  bindGold(detail, gold);
}

function bindGold(detail, gold) {
  const panel = $("gold-panel");
  if (!panel) return;
  const send = (body) => api(`/api/jobs/${detail.job.id}/gold`, jsonBody(body));
  if ($("gold-threshold")) $("gold-threshold").onchange = () => {
    goldView.threshold = Number($("gold-threshold").value);
    panel.innerHTML = goldPanelHtml(gold);
    bindGold(detail, gold);
  };
  if ($("gold-count")) $("gold-count").onchange = () => { goldView.count = Number($("gold-count").value); };
  const actions = {
    "draw-all": async () => {
      const result = await send({ action: "draw", count: goldView.count });
      toast(`已抽出 ${result.drawn} 条，请逐组查看`);
      await refreshGold(detail);
    },
    draw: async (group) => {
      await send({ action: "draw", dimension: group.dimension, label: group.label, count: group.drawn + goldView.count });
      await openGoldCheck(detail, group);
      await refreshGold(detail);
    },
    check: (group) => openGoldCheck(detail, group),
    confirm: async (group) => {
      if (!await confirmBox("确认为训练金标", `${dimName(group.dimension)} 的 ${group.label} 抽检正确率 ${group.rate}%，将把剩余 ${group.waiting} 个候选标签确认为金标。`)) return;
      const result = await send({ action: "confirm", dimension: group.dimension, label: group.label, threshold: goldView.threshold });
      toast(`已确认 ${result.confirmed} 个标签`);
      render();
    },
    "confirm-all": async () => {
      const ready = gold.groups.filter((group) => goldState(group).action === "confirm");
      const waiting = ready.reduce((sum, group) => sum + group.waiting, 0);
      if (!await confirmBox("确认全部达标分组", `${ready.length} 组抽检正确率不低于 ${goldView.threshold}%，将确认 ${dsNumber(waiting)} 个候选标签。`)) return;
      const result = await send({ action: "confirm", threshold: goldView.threshold });
      toast(`已确认 ${result.groups} 组，共 ${result.confirmed} 个标签`);
      render();
    },
    revoke: async (group) => {
      if (!await confirmBox("撤回金标", `${dimName(group.dimension)} 的 ${group.label} 会退回候选标签，人工改过的保留。`)) return;
      const result = await send({ action: "revoke", dimension: group.dimension, label: group.label });
      toast(`已撤回 ${result.revoked} 个标签`);
      render();
    },
  };
  panel.querySelectorAll("[data-gold]").forEach((btn) => btn.onclick = async () => {
    btn.disabled = true;
    try {
      await actions[btn.dataset.gold](gold.groups[Number(btn.dataset.group)]);
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
    }
  });
}

async function openGoldCheck(detail, group) {
  const jobId = detail.job.id;
  const query = new URLSearchParams({ dimension: group.dimension, label: group.label });
  const { items } = await api(`/api/jobs/${jobId}/gold/checks?${query}`);
  const total = items.length;
  const queue = items.filter((item) => !item.verdict);
  const labelKey = { input: "input_label", output: "output_label", qr: "joint_label" };
  const stageName = { input: "输入标签", output: "输出标签", qr: "联合标签" };
  const paint = () => {
    const item = queue[0];
    if (!item) {
      closeDrawer();
      toast("这组抽检已看完");
      return;
    }
    const others = allowedLabels(detail, item.dimension).filter((label) => label !== item.label);
    openDrawer(`抽检 ${total - queue.length + 1} / ${total}`, `
      <div class="gold-check">
        <div class="muted">${esc(item.sample_key || item.sample_id)} · ${esc(dimName(item.dimension))}</div>
        <div class="gold-verdict"><span>${stageName[item.stage]}</span>${labelPill(item.label)}</div>
        ${item.stage === "output" ? "" : `<h3>输入</h3><div class="block">${esc(item.prompt || "无")}</div>`}
        ${item.stage === "input" ? "" : `<h3>输出</h3><div class="block">${esc(item.response || "无")}</div>`}
        ${item.stage === "output" && item.prompt ? `<details class="advanced"><summary>查看对应输入</summary><div class="block">${esc(item.prompt)}</div></details>` : ""}
        ${item.quote ? `<p class="muted">模型依据：${esc(item.quote)}</p>` : ""}
        <div class="gold-actions">
          <button class="primary" id="gold-pass">标签正确</button>
          <div><span class="muted">不对，应为</span><div class="chips">${others.map((label) => `<button class="chip ${labelClass(label)}" data-fix="${esc(label)}">${label === "relabel" ? "维度不对" : esc(label)}</button>`).join("")}</div></div>
        </div>
      </div>`);
    $("drawer-body").scrollTop = 0;
    const settle = (work) => async () => {
      const buttons = $("drawer-body").querySelectorAll(".gold-actions button");
      buttons.forEach((btn) => { btn.disabled = true; });
      try {
        await work();
        queue.shift();
        if (!$("drawer").hidden) paint();
        await refreshGold(detail);
      } catch (err) {
        buttons.forEach((btn) => { btn.disabled = false; });
        toast(err.message);
      }
    };
    $("gold-pass").onclick = settle(() => api(`/api/jobs/${jobId}/gold`, jsonBody({ action: "pass", sample_id: item.sample_id, stage: item.stage })));
    $("drawer-body").querySelectorAll("[data-fix]").forEach((btn) => btn.onclick = settle(
      () => api(`/api/jobs/${jobId}/manual`, jsonBody({ sample_id: item.sample_id, [labelKey[item.stage]]: btn.dataset.fix })),
    ));
  };
  paint();
}
