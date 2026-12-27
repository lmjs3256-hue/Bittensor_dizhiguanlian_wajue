"use strict";

const $ = (selector) => document.querySelector(selector);
const state = {
  // 本次会话是不是在「跑服务的那台电脑」上打开的。
  // 远程访问面板、API key 面板都只该在本机出现：前者是主机地址与访问口令，
  // 后者是能改额度和换 key 的入口，远程能看到就等于把管理面暴露出去。
  isLocal: true,
  // 本机专属接口（口令 / key 池）在远程会被后端 403，记下来避免反复重试。
  localOnlyBlocked: false,
  lastResult: null,
  // 最近一次成功取得的起始地址画像；扫描结果中的空占位不能覆盖它。
  seedProfile: { address: "", profile: null, rpcBalance: null, apiRequests: 0 },
  library: [],
  books: [],
  bookSearch: "",
  categories: [],
  bookFilter: "",
  librarySearch: "",
  libraryRole: "",
  depthFilter: "all",
  // 强度筛选：all / strong（强及以上）/ mid（中及以上）/ weak（含弱）
  strengthFilter: "all",
  // 强度排序：null 不排序（后端原始顺序）→ "desc" 高到低 → "asc" 低到高
  strengthSort: null,
  // 余额排序：null 不排序 → "desc" 高到低 → "asc" 低到高；未获取的地址永远排最后。
  // 余额排序与强度排序互斥：设其中一个会清掉另一个。
  balanceSort: null,
  // 余额过滤：只显示余额 >= 阈值的地址；未获取的地址保留（不误删）。
  balanceFilterMin: "",
  // 当前可见页按需查到的含质押总余额 {address: tao|null}；不清空，翻页复用。
  balanceTotalCache: {},
  // 关联层级上限：默认 3 级，最高 10 级。层级只决定 BFS 向下走多少跳，
  // 单边门槛、累计门槛、交易所/公共地址截止等规则在每一级都一样。
  maxDepth: 10,
  defaultDepth: 3,
  // 上次保存到本机的三把金额尺（后端 settings.json），用于提示是否有改动。
  savedThresholds: { min_edge_tao: "1", min_total_tao: "1", min_direct_tao: "0" },
  // 金额筛选：按流入/流出 TAO 过滤掉金额很小的“轻微关联”，只影响显示（和地址 TXT 导出），不重新查询。
  amountFilter: { mode: "off", min: "" },
  taostatsConfigured: null,
  taostatsKeyStorage: "",
  apiKeyBodyOpen: true,
  apiKeyFoldApplied: false,
  // Taostats key 池：已保存的项只有 id/masked/剩余额度，新加的项带 _new + 明文。
  keyPool: [],
  keyPoolPerKey: 5,
  // 手动「移除关联」的地址：本次会话内刷新重查时作为 removed_addresses 传给后端，
  // 这些地址及其线索的下游都不会再出现。新查询（非刷新）会清空。
  //
  // 0.9.5 起这些地址同时会写进数据库（`removed_relations` 表，全机共享），
  // 所以刷新页面、重启服务都还在；这里保留内存副本只是为了"立刻从当前表格
  // 里去掉，不等重新查询"。
  removedAddresses: new Set(),
  // 数据库里的干扰地址清单（全机共享），用于底部「已移除」小条与恢复列表。
  removedList: [],
  // 被移除地址的"直接往来地址"集合：与后端 pruned_contacts 同一套规则，
  // 用于本地即刻剔除下游，避免"点了没反应要等刷新"的错觉。
  removedContacts: null,
  // 勾选「过滤交易所/验证者/公共地址」后本地隐藏的地址 → 原始行。
  // 与 removedAddresses 分开：过滤是可逆的显示开关，不是删除决定。
  filteredOut: new Map(),
  // 本次会话被「标为交易所」的地址：它们下游只经由该地址连通的关联地址先在
  // 页面上隐藏（不发回后端，避免误伤还有别的通路的地址）；刷新重查由后端按终点规则处理。
  exchangePruned: new Set(),
  // 关联地址分页：每页条数可选 10/20/50/100，默认 10。
  page: 1,
  pageSize: 10,
  // 同步目标标签组的默认值只在换了一个扫描地址时重算，避免刷新结果时覆盖手动选择。
  syncTargetSeed: "",
  syncTargetTouched: false,
  // 最近一次批量导入摘要：null 表示没有可撤回的导入。
  lastImport: null,
  // 外发预置地址库概况：{groups, addresses}，只用来提示按钮内容。
  seedInfo: { groups: 0, addresses: 0 },
  // 整组改分类：{kind: "book"|"label", name: "组名"}，null 表示没有在改。
  groupCategory: null,
  // 整组改名：{kind: "book"|"label", name: "组名"}，null 表示没有在改名。
  groupRename: null,
  // 组内「手动添加地址」：{kind, name}，null 表示没有打开输入框。
  groupAdd: null,
  // 合并群组面板：picked 存 `${kind}\u0000${name}`，mode 为 new / inherit。
  merge: { open: false, picked: new Set(), mode: "new" },
  libraryGroupsOpen: new Set(),
  // 地址库组内分页：groupId → 页码（1 起）。预置验证者有上千条，整组铺开
  // 会把浏览器拖死，所以每组单独分页，翻页不影响折叠状态。
  libraryGroupPages: new Map(),
  // 每次渲染时记下「组 → 该组所有行 ID」，供全选 / 翻页使用。
  libraryGroupIndex: new Map(),
  // 选中集合按 ID 存，跨页保留：翻到第 2 页不会把第 1 页的勾选丢掉。
  librarySelection: new Set(),
  history: { offset: 0, total: 0, items: [] },
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

function number(value) {
  if (value === null || value === undefined) return "-";
  return new Intl.NumberFormat("zh-CN").format(value);
}

function shortAddr(value) {
  const text = String(value || "");
  return text.length > 8 ? `${text.slice(0, 4)}…${text.slice(-4)}` : text;
}

// 起始地址画像：注册日期 / 历史交易次数 / 日均频次 / 余额。
// 每个值都可能缺失，缺失就写「未获取」并说明原因，不拿 0 顶替。

// 画像默认放在左侧栏空白处；窄屏侧栏变成顶部横条时，整块搬回结果区，
// 否则四个指标会被挤成一条极窄的竖列。
const SIDE_SEED_NARROW = window.matchMedia("(max-width: 950px)");

function placeSideSeed() {
  const card = $("#side-seed");
  const slot = $("#seed-card-slot");
  if (!card || !slot) return;
  const narrow = SIDE_SEED_NARROW.matches;
  if (narrow && card.parentElement !== slot) {
    slot.appendChild(card);
    card.classList.add("in-slot");
  } else if (!narrow && card.parentElement === slot) {
    const status = $(".aside-status");
    status.parentElement.insertBefore(card, status);
    card.classList.remove("in-slot");
  }
}

function setSeedAddress(address) {
  const full = String(address || "").trim();
  const code = $("#seed-result-address");
  if (!code) return;
  code.textContent = full ? shortAddr(full) : "-";
  code.dataset.full = full;
  code.title = full || "";
}

function hasSeedProfileValues(profile) {
  if (!profile || typeof profile !== "object") return false;
  return [
    profile.registered_on,
    profile.stake_event_count,
    profile.transfer_count,
    profile.daily_frequency,
    profile.balance_total_tao,
    profile.balance_free_tao,
    profile.balance_staked_tao,
  ].some((value) => value !== null && value !== undefined && value !== "");
}

function rememberSeedProfile(seed, profile, rpcBalance = null, apiRequests = 0) {
  const address = String(seed || "").trim();
  if (!address || !hasSeedProfileValues(profile)) return false;
  state.seedProfile = {
    address,
    profile: { ...profile },
    rpcBalance,
    apiRequests: Number(apiRequests) || 0,
  };
  return true;
}

function restoreSeedProfile(seed) {
  const address = String(seed || "").trim();
  const cached = state.seedProfile;
  if (!address || !cached.profile || cached.address !== address) return false;
  renderSeedProfile(cached.profile, cached.rpcBalance);
  return true;
}

function renderSeedProfile(profile, rpcBalance) {
  const placeholder = "未获取";

  const registered = profile.registered_on || null;
  $("#seed-result-registered").textContent = registered || placeholder;
  const registeredNote = $("#seed-result-registered-note");
  if (registered && profile.registered_on_network) {
    registeredNote.textContent = `注册网络 ${profile.registered_on_network}`;
  } else {
    registeredNote.textContent = registered ? "" : "需要 Taostats API key";
  }

  // 质押操作次数（质押 + 解质押各算一次），不是普通转账笔数。
  const rawCount = Number.isFinite(profile.stake_event_count)
    ? profile.stake_event_count
    : (Number.isFinite(profile.transfer_count) ? profile.transfer_count : null);
  const count = rawCount;
  $("#seed-result-txcount").textContent = count === null ? placeholder : number(count) + " 次";
  const countNote = $("#seed-result-txcount-note");
  const scope = profile.stake_event_scope || profile.transfer_count_scope;
  if (scope === "local_index") {
    countNote.textContent = "本地索引无质押事件，改为转账笔数";
  } else {
    countNote.textContent = count === null ? "需要 Taostats API key" : "质押 + 解质押";
  }

  const daily = Number.isFinite(profile.daily_frequency) ? profile.daily_frequency : null;
  $("#seed-result-daily").textContent = daily === null ? placeholder : `${daily} 次/天`;
  $("#seed-result-daily-note").textContent =
    daily === null
      ? (count === null ? "需要 Taostats API key" : "缺质押次数或注册日期")
      : `按 ${number(profile.active_days)} 天算`;

  // 余额优先用「含质押」的总余额，退回 RPC 可用的自由余额。
  const total = profile.balance_total_tao;
  const shown = total !== null && total !== undefined ? total : rpcBalance;
  $("#seed-result-balance").textContent = formatTao(shown, true);
  const balanceNote = $("#seed-result-balance-note");
  const parts = [];
  if (profile.balance_free_tao !== null && profile.balance_free_tao !== undefined) {
    parts.push(`可用 ${formatTao(profile.balance_free_tao)}`);
  }
  if (profile.balance_staked_tao !== null && profile.balance_staked_tao !== undefined) {
    parts.push(`质押 ${formatTao(profile.balance_staked_tao)}`);
  }
  balanceNote.textContent = parts.length
    ? parts.join(" · ")
    : (shown === null || shown === undefined ? "未取得余额" : "RPC 可用余额");
}

// 扫描第一步：只查起始地址画像，先填左栏。
// 返回本次真实花掉的 Taostats 请求数（0~2），由调用方从本轮额度里扣掉。
// 任何失败都只是「画像未获取」，不能让扫描停在这里。
async function prefetchSeedProfile(seed, dataSource) {
  const card = $("#side-seed");
  // 先把卡片显示出来并标成「正在查询」，避免用户以为按钮没反应。
  setSeedAddress(seed);
  if (card) card.classList.remove("hidden");
  $("#seed-result-registered").textContent = "查询中…";
  $("#seed-result-txcount").textContent = "查询中…";
  $("#seed-result-daily").textContent = "查询中…";
  $("#seed-result-balance").textContent = "查询中…";
  $("#seed-result-registered-note").textContent = "";
  $("#seed-result-txcount-note").textContent = "";
  $("#seed-result-daily-note").textContent = "";
  $("#seed-result-balance-note").textContent = "";
  try {
    const data = await api("/api/seed-profile", {
      method: "POST",
      body: JSON.stringify({ seed, data_source: dataSource }),
    });
    const profile = data.seed_profile || {};
    if (rememberSeedProfile(seed, profile, null, data.api_requests)) {
      renderSeedProfile(profile, null);
    } else {
      restoreSeedProfile(seed);
    }
    (data.warnings || []).forEach((text) => toast(text, true));
    return Number(data.api_requests) || 0;
  } catch (error) {
    if (!restoreSeedProfile(seed)) renderSeedProfile({}, null);
    toast(`起始地址画像未获取：${error.message}`, true);
    return 0;
  }
}

async function querySeedProfileOnly() {
  const seed = $("#seed").value.trim();
  if (!seed) {
    toast("请先输入起始地址。", true);
    return;
  }
  if (!/^[1-9A-HJ-NP-Za-km-z]{47,48}$/.test(seed)) {
    toast("起始地址不是有效的 SS58 地址。", true);
    return;
  }
  const button = $("#query-seed-profile");
  if (!button) return;
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "查询中…";
  $("#side-seed").classList.remove("hidden");
  setSeedAddress(seed);
  try {
    const dataSource = $("#taostats-source")?.checked ? "taostats" : "local";
    const requests = await prefetchSeedProfile(seed, dataSource);
    if (requests >= 0) {
      toast(hasSeedProfileValues(state.seedProfile.profile)
        ? "起始地址画像查询完成。"
        : "画像查询完成，但服务未返回可显示字段，请查看提示。",
        !hasSeedProfileValues(state.seedProfile.profile));
    }
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function formatTao(value, suffix = false) {
  if (value === null || value === undefined || value === "") return "未获取";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "未获取";
  const formatted = new Intl.NumberFormat("zh-CN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(parsed);
  return suffix ? `${formatted} TAO` : formatted;
}

function shortsNumber(value, digits = 4) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "-";
  return new Intl.NumberFormat("zh-CN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: digits,
  }).format(parsed);
}

function shortsParamValue(item) {
  const value = item.value;
  if (typeof value === "boolean") return value ? "开启" : "关闭";
  if (value === null || value === undefined) return "未读到";
  if (item.name === "min_notional") return `${shortsNumber(Number(value) / 1e9, 4)} TAO`;
  if (item.name === "cover_bps" || item.name === "dump_cover_bps") {
    return `${shortsNumber(Number(value) / 10000, 2)} 倍 (${shortsNumber(value, 0)} bps)`;
  }
  if (item.name.endsWith("_bps")) return `${shortsNumber(Number(value) / 100, 2)}% (${shortsNumber(value, 0)} bps)`;
  if (item.name === "max_short_duration_blocks" || item.name === "max_long_duration_blocks") {
    return `${shortsNumber(Number(value) / 7200, 2)} 天 (${shortsNumber(value, 0)} 块)`;
  }
  if (item.name === "charge_interval_blocks") {
    return `${shortsNumber(Number(value) / 300, 2)} 小时 (${shortsNumber(value, 0)} 块)`;
  }
  return shortsNumber(value, 0);
}

function renderShortsRootParams(payload) {
  const params = payload.root_parameters || [];
  if (!params.length) return "";
  const groups = [
    { title: "开关（root 可直接开关）", setter: "switch" },
    { title: "做空参数 · set_short_params", setter: "set_short_params" },
    { title: "做多参数 · set_long_params", setter: "set_long_params" },
    { title: "公共参数 · set_lending_params", setter: "set_lending_params" },
    { title: "每块工作量 · set_work_budgets", setter: "set_work_budgets" },
  ];
  const sourceText = { chain: "链上实读", default: "出厂默认", unreadable: "读取失败·已回退" };
  const rows = groups.map((group) => {
    const items = params.filter((item) => item.setter === group.setter);
    if (!items.length) return "";
    return `<div class="shorts-params-group"><b>${esc(group.title)}</b>${items
      .map((item) => {
        const source = sourceText[item.source] || item.source;
        return `<div class="shorts-param-row">
          <span>${esc(item.label)}</span>
          <span class="shorts-param-value">${esc(shortsParamValue(item))}</span>
          <code>${esc(item.unit)}</code>
          <span class="shorts-param-source ${esc(item.source)}">${esc(source)}</span>
        </div>`;
      })
      .join("")}</div>`;
  }).join("");
  const limits = payload.runtime_limits || {};
  const limitHint = limits.max_charges_per_block
    ? `每块计息/到期硬上限 ${shortsNumber(limits.max_charges_per_block, 0)} / ${shortsNumber(limits.max_expiries_per_block, 0)} 笔（runtime 常量，非 root 参数）`
    : "";
  let opened = true;
  try { opened = localStorage.getItem("shorts-root-params-open") !== "0"; } catch (_) { /* 隐私模式下忽略 */ }
  return `<details class="shorts-params"${opened ? " open" : ""}>
    <summary class="shorts-params-head"><h3>Root 可调参数（只读）· 点击折叠/展开</h3><span>${esc(limitHint)}</span></summary>
    <div class="shorts-params-body">${rows}</div>
  </details>`;
}

function renderShortsQuote(payload) {
  const box = $("#shorts-result");
  if (!box) return;
  const capacity = payload.capacity || {};
  const scenario = payload.scenario || {};
  const lending = payload.lending || {};
  const warnings = [...(scenario.warnings || []), ...(capacity.warnings || [])];
  const switchText = lending.shorting_enabled === true ? "已开启"
    : lending.shorting_enabled === false ? "已关闭" : "未读到";
  const stateText = lending.live ? "链上已上线" : "未上线（按出厂参数估算）";
  const cards = (items) => items.map((item) => `
    <div class="shorts-card${item.accent ? " accent" : ""}">
      <span>${esc(item.label)}</span><b>${esc(item.value)}</b>
      ${item.hint ? `<small>${esc(item.hint)}</small>` : ""}
    </div>`).join("");

  box.innerHTML = `
    <div class="shorts-state">
      <span>SN<b>${esc(payload.netuid)}</b></span>
      <span>Lending：<b>${esc(stateText)}</b></span>
      <span>做空开关：<b>${esc(switchText)}</b></span>
      <span>已用额度：<b>${shortsNumber(lending.used_proceeds_tao, 4)} TAO</b></span>
      <span>使用率：<b>${shortsNumber(capacity.utilization_percent, 2)}%</b></span>
    </div>
    ${renderShortsRootParams(payload)}
    <div class="shorts-grid">${cards([
      { label: "子网做空总额度", value: `${shortsNumber(capacity.total_cap_tao, 4)} TAO`, accent: true, hint: "已用 + 剩余 = 上限" },
      { label: "当前可做空额度", value: `${shortsNumber(capacity.available_tao, 4)} TAO`, accent: true, hint: "按链上已用额度扣除" },
      { label: "用满额度预计跌幅", value: `${shortsNumber(capacity.price_impact_percent, 4)}%`, hint: "开仓后价格 " + shortsNumber(capacity.spot_after, 8) + " TAO/alpha" },
      { label: "用满额度需抵押", value: `${shortsNumber(capacity.collateral_tao, 4)} TAO`, hint: "卖出所得 + 自有抵押 ≥ 4 × 借出 alpha 估值" },
    ])}</div>
    <div class="shorts-grid">${cards([
      { label: scenario.source === "input" ? "本次做空额度" : "默认场景（剩余额度）", value: `${shortsNumber(scenario.proceeds_tao, 4)} TAO` },
      { label: "本次价格冲击", value: `${shortsNumber(scenario.price_impact_percent, 4)}%`, accent: true, hint: "价格 " + shortsNumber(scenario.spot_tao_per_alpha, 8) + " → " + shortsNumber(scenario.spot_after, 8) + " TAO/alpha" },
      { label: "铸造并卖出的 alpha", value: `${shortsNumber(scenario.minted_alpha, 4)} α` },
      { label: "本次需自有抵押", value: `${shortsNumber(scenario.collateral_tao, 4)} TAO`, hint: "开仓后固定，不能追加" },
    ])}</div>
    ${warnings.length ? `<div class="shorts-note shorts-warn">${warnings.map((item) => `· ${esc(item)}`).join("<br>")}</div>` : ""}
    ${(payload.notes || []).map((item) => `<div class="shorts-note">· ${esc(item)}</div>`).join("")}
  `;
  box.classList.remove("hidden");
  const paramsToggle = box.querySelector(".shorts-params");
  if (paramsToggle && !paramsToggle.dataset.toggleBound) {
    paramsToggle.dataset.toggleBound = "1";
    paramsToggle.addEventListener("toggle", () => {
      try {
        localStorage.setItem("shorts-root-params-open", paramsToggle.open ? "1" : "0");
      } catch (_) { /* 隐私模式下忽略 */ }
    });
  }
}

async function queryShortsQuote() {
  const button = $("#shorts-query");
  const netuid = Number($("#shorts-netuid")?.value || "");
  const amountRaw = String($("#shorts-amount")?.value || "").trim();
  if (!Number.isInteger(netuid) || netuid < 1 || netuid > 65535) {
    toast("请输入 1–65535 之间的子网编号。", true);
    return;
  }
  const body = { netuid };
  if (amountRaw !== "") {
    const amount = Number(amountRaw);
    if (!Number.isFinite(amount) || amount < 0) {
      toast("做空额度必须是大于等于 0 的数字。", true);
      return;
    }
    body.short_amount = amount;
  }
  if (!button) return;
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "查询中…";
  try {
    const response = await fetch("/api/shorts/quote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `查询失败（HTTP ${response.status}）`);
    renderShortsQuote(data);
    toast(`SN${netuid} 做空额度计算完成。`);
  } catch (error) {
    toast(`查询失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function libraryName(label, category) {
  const name = String(label || category || "未命名").trim();
  return name.endsWith("地址库") ? name : `${name}地址库`;
}

function sourceLabel(value) {
  return ({
    taostats: "Taostats",
    local: "本地索引",
  })[value] || value;
}

function coverageLabel(value) {
  return ({
    TAOSTATS_INDEX: "Taostats 历史索引",
    TAOSTATS_AND_LOCAL: "Taostats + 本地索引",
    LOCAL_INDEX: "本地索引",
    NO_DATA: "无可用数据",
  })[value] || value;
}

function freshnessLabel(value, data) {
  if (value === "EMPTY_INDEX" && data.data_source === "taostats" && data.api_requests > 0) {
    return "接口查询完成 · 0 条转账";
  }
  return ({
    LOCAL_INDEX: "本地索引结果",
    EMPTY_INDEX: "索引为空",
    TAOSTATS_INDEX: "Taostats 查询结果",
    TAOSTATS_PARTIAL: "Taostats 部分结果",
    LOCAL_FALLBACK: "仅本地回退结果",
    TAOSTATS_UNAVAILABLE: "Taostats 暂不可用",
  })[value] || value;
}

function setApiKeyBody(open) {
  $("#api-key-body").classList.toggle("hidden", !open);
  const toggle = $("#toggle-api-key");
  if (toggle) {
    toggle.textContent = open ? "收起" : "管理 key";
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
  }
  state.apiKeyBodyOpen = open;
}

function showTaostatsKeyStatus(configured, storage) {
  const status = $("#taostats-status");
  const detail = $("#taostats-key-status");
  if (typeof configured !== "boolean") {
    status.textContent = "后台版本较旧；请重启服务后设置 API key";
    detail.textContent = "设置 API key 前请先更新并重启服务。";
    state.taostatsConfigured = null;
    setApiKeyBody(true);
    return;
  }
  state.taostatsConfigured = configured;
  state.taostatsKeyStorage = storage || state.taostatsKeyStorage || "";
  // 远程设备不显示把数：key 数量、额度、加密方式都属于主机的管理信息。
  // 这里直接给中性文案并返回，别让后面的分支把数字又写回去。
  if (!state.isLocal) {
    status.textContent = configured ? "密钥已由主机配置" : "主机尚未配置密钥";
    status.classList.toggle("warn-text", !configured);
    const counter = $("#api-key-count");
    if (counter) counter.textContent = configured ? "由主机管理" : "主机尚未配置";
    detail.textContent = "密钥由主机管理；远程设备只能使用，不能查看或修改。";
    return;
  }
  const count = state.keyPool.length;
  const perKey = state.keyPoolPerKey || 5;
  if (configured && count > 1) {
    status.textContent = `已配置 ${count} 把 · 合计 ${count * perKey} 次/分钟`;
  } else {
    status.textContent = configured ? "已配置 1 把" : "尚未配置";
  }
  status.classList.toggle("warn-text", !configured);
  const counter = $("#api-key-count");
  if (counter) {
    counter.textContent = count
      ? `${count} 把 · 每分钟最多 ${count * perKey} 次`
      : "还没有 key，在下面粘贴一把";
  }
  if (!configured) {
    detail.textContent = "勾选「使用 Taostats 历史索引」前必须先保存 key，否则查询会被拒绝。";
  } else if (!state.isLocal) {
    detail.textContent = "密钥由主机管理，远程设备只能使用、不能查看或修改。";
  } else if (state.taostatsKeyStorage === "dpapi") {
    detail.textContent = "key 已加密保存在本机（Windows DPAPI，绑定当前用户），服务重启后自动恢复，不会回显。";
  } else if (state.taostatsKeyStorage === "plain") {
    detail.textContent = "key 已保存在本机 data\\settings.json（当前系统不支持加密，为明文），服务重启后自动恢复，不会回显。";
  } else {
    detail.textContent = "key 只存在当前进程内存：服务重启后需要重新输入。";
  }
  // 不再因为「没配置」就自动折叠：没 key 的人最需要看到添加入口。
  // 只在首次进入时按存储的折叠偏好设置一次，之后的开关交给用户。
  if (!state.apiKeyFoldApplied) {
    state.apiKeyFoldApplied = true;
    restoreApiKeyFold();
  }
  renderKeyPool();
}

/* key 面板的折叠状态：默认展开，记住用户的选择。 */
const API_KEY_FOLD_KEY = "wallet-link-apikey-folded";

function setApiKeyFolded(folded) {
  setApiKeyBody(!folded);
  try {
    window.localStorage.setItem(API_KEY_FOLD_KEY, folded ? "1" : "0");
  } catch { /* 隐私模式下 localStorage 可能不可用，忽略即可 */ }
}

function restoreApiKeyFold() {
  let folded = false;
  try {
    folded = window.localStorage.getItem(API_KEY_FOLD_KEY) === "1";
  } catch { /* 读不到就按默认展开 */ }
  setApiKeyBody(!folded);
}

/* 每分钟额度输入框与当前生效值同步。
   升级套餐（例如免费 5 → 60）后必须能改，否则本地保护窗口会一直按 5 拦，
   明明有额度却一直提示"限速"。 */
function syncRateLimitInput() {
  const input = $("#rate-per-minute");
  if (!input) return;
  const perKey = state.keyPoolPerKey || 5;
  input.value = String(perKey);
  const hint = $("#rate-limit-hint");
  if (hint) {
    const keys = state.keyPool.length || 1;
    hint.textContent =
      `免费档是 5；升级后按实际填。当前生效 ${perKey} 次/分钟/把；` +
      `${keys} 把 key 合计 ${perKey * keys} 次/分钟。` +
      "Taostats 没有接口能让本地问出你的套餐额度，所以只能由你声明。";
  }
}

async function saveRateLimit(button) {
  const input = $("#rate-per-minute");
  if (!input) return;
  const value = Number(input.value);
  if (!Number.isFinite(value) || value < 1) {
    toast("每分钟额度要填一个大于 0 的整数。", true);
    input.focus();
    return;
  }
  if (button) button.disabled = true;
  try {
    const result = await api("/api/settings/taostats/rate", {
      method: "POST",
      body: JSON.stringify({ per_minute: Math.floor(value) }),
    });
    state.keyPoolPerKey = result.per_minute;
    await loadKeyPool();
    showTaostatsKeyStatus(state.taostatsConfigured, state.taostatsKeyStorage);
    const keys = state.keyPool.length || 1;
    toast(
      `已设为每把 key ${result.per_minute} 次/分钟；${keys} 把合计 ${result.per_minute * keys} 次/分钟。立即生效。`,
      false
    );
  } catch (error) {
    toast(`保存额度失败：${error.message}`, true);
  } finally {
    if (button) button.disabled = false;
  }
}

/* -- Taostats key 池 --------------------------------------------------------
   多人同时查会互相挤：单把 key 每分钟只有 5 次额度，先到的人占满、后到的人
   直接吃 429。多把 key 各占一份额度，池子按「剩余额度最多」调度。

   页面上的池是**整体替换**的语义：本地编辑完点「保存全部 key」，服务端照单
   全收。已存在的 key 在服务端会保留运行时状态（窗口计数、冷却）。 */
function renderKeyPool() {
  const list = $("#keypool-list");
  const capacity = $("#keypool-capacity");
  if (!list) return;
  const items = state.keyPool;
  const activeCount = items.filter((item) => !item.disabled).length;
  if (capacity) {
    const perKey = state.keyPoolPerKey || 5;
    capacity.textContent = items.length
      ? `${items.length} 把 · 可用 ${activeCount} 把 · 合计 ${activeCount * perKey} 次/分钟`
      : "还没有 key";
  }
  if (!items.length) {
    list.classList.add("is-empty");
    list.innerHTML = '<div class="keypool-empty">还没有配置 key。</div>';
    return;
  }
  list.classList.remove("is-empty");
  list.innerHTML = items
    .map((item, index) => {
      // 服务端只给尾四位和运行状态；`_new` 表示这把是页面上刚粘贴、还没保存的。
      const masked = item._new ? "待保存（未验证）" : esc(item.masked || "****");
      const label = esc(item.label || "未命名");
      const cooling = Number(item.cooldown_seconds || 0);
      const remain = item._new ? "-" : `${item.remaining}/${state.keyPoolPerKey || 5}`;
      const disabled = Boolean(item.disabled);
      const tone = disabled ? "off" : cooling > 0 ? "warn" : item._new ? "muted" : "";
      const note = disabled
        ? `已停用${item.disabled_reason ? ` · ${esc(item.disabled_reason)}` : "（手动停用）"}`
        : cooling > 0
          ? `冷却中 ${cooling} 秒${item.last_error ? ` · ${esc(item.last_error)}` : ""}`
          : item._new
            ? "保存后才会计入额度"
            : `本分钟剩余 ${remain}`;
      return `<div class="keypool-row${tone ? " " + tone : ""}">
        <span class="keypool-label">${label}</span>
        <code class="keypool-mask">${masked}</code>
        <span class="keypool-usage">${note}</span>
        <button class="ghost keypool-toggle" type="button" data-keypool-toggle="${index}" title="${disabled ? "启用这把 key（点「保存全部 key」后生效）" : "停用这把 key，避免反复打到失效额度（点「保存全部 key」后生效）"}">${disabled ? "启用" : "停用"}</button>
        <button class="ghost keypool-remove" type="button" data-keypool-remove="${index}" title="从列表移除（点「保存全部 key」后生效）">移除</button>
      </div>`;
    })
    .join("");
}

function addKeyPoolEntry() {
  const keyInput = $("#keypool-new-key");
  const labelInput = $("#keypool-new-label");
  const secret = String(keyInput?.value || "").trim();
  if (!secret) {
    toast("先粘贴 API key。", true);
    keyInput?.focus();
    return;
  }
  if (state.keyPool.some((item) => item._new && item.key === secret)) {
    toast("这把 key 已经在列表里了。", true);
    return;
  }
  state.keyPool.push({
    _new: true,
    key: secret,
    label: String(labelInput?.value || "").trim(),
    masked: `****${secret.slice(-4)}`,
  });
  if (keyInput) keyInput.value = "";
  if (labelInput) labelInput.value = "";
  renderKeyPool();
}

async function saveKeyPool(button) {
  if (button) button.disabled = true;
  try {
    // 已保存的 key 服务端不会再给明文，所以不能回传 key 本身——只能用 id
    // 标记"保留这一把"，新加的才带明文。服务端按 id 从内存取回原文。
    const payload = state.keyPool.map((item) =>
      item._new
        ? {
            key: item.key,
            label: item.label || "",
            disabled: Boolean(item.disabled),
            disabled_reason: item.disabled_reason || "",
          }
        : {
            id: item.id,
            label: item.label || "",
            disabled: Boolean(item.disabled),
            disabled_reason: item.disabled_reason || "",
          }
    );
    const result = await api("/api/settings/taostats/keys", {
      method: "POST",
      body: JSON.stringify({ keys: payload }),
    });
    await loadKeyPool();
    showTaostatsKeyStatus(result.configured, result.storage);
    const perKey = state.keyPoolPerKey || 5;
    const activeCount = state.keyPool.filter((item) => !item.disabled).length;
    toast(
      state.keyPool.length
        ? `已保存 ${state.keyPool.length} 把 key，其中 ${activeCount} 把可用，合计 ${activeCount * perKey} 次/分钟。`
        : "已清空所有 key。",
      false
    );
  } catch (error) {
    toast(`保存 key 失败：${error.message}`, true);
  } finally {
    if (button) button.disabled = false;
  }
}

async function loadKeyPool() {
  // 远程设备不碰 key 管理接口：后端对它 403，前端也没必要一直去撞。
  // 「有没有配 key」由 /api/overview 的 taostats_configured 给出，够用。
  if (!state.isLocal) {
    state.keyPool = [];
    renderKeyPool();
    return null;
  }
  try {
    const data = await api("/api/settings/taostats/keys");
    state.keyPool = (data.items || []).map((item) => ({ ...item }));
    state.keyPoolPerKey = data.per_key_rate || 5;
    syncRateLimitInput();
    renderKeyPool();
    return data;
  } catch (error) {
    // 旧后端没有这个接口：退化成"只显示有没有配 key"，不报错打扰用户。
    state.keyPool = [];
    renderKeyPool();
    return null;
  }
}

function toast(message, error = false) {
  const el = $("#toast");
  el.textContent = message;
  el.className = `toast show${error ? " error" : ""}`;
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => { el.className = "toast"; }, 4600);
}

function setTheme(mode, persist = true) {
  if (mode === "warm") document.documentElement.dataset.theme = "eye";
  else if (mode === "darkgray") document.documentElement.dataset.theme = "darkgray";
  else delete document.documentElement.dataset.theme;
  $("#theme-select").value = mode;
  if (persist) {
    try {
      localStorage.setItem("wallet-link-theme", mode);
      localStorage.removeItem("wallet-link-eye-mode");
    }
    catch (_) { /* Preference storage is optional. */ }
  }
}

/* -- 使用者标识（多人共用一台主机时区分"谁查的"）-------------------------
   大家共用一个访问口令，口令本身不区分人。「每人只看自己的查询记录」需要
   另一套标识，但不值得为此做账号体系。这里做法很轻：

   - 第一次访问时让用户起个名字（或自动生成一个），存在 localStorage；
   - 之后每个请求都带 `X-Client-Name`；
   - 后端据此给查询记录打 owner，列表只返回自己的。

   这个名字**不是权限**：伪造它最多看到别人的查询记录，改不了别的东西。
   地址库本来就是全机共享的（谁改都生效，以最后标记为准）。
   没有名字时（单机自己用）一切照旧，不会平白多一步。 */
const CLIENT_NAME_KEY = "wallet-link-client-name";

function clientName() {
  try {
    return (localStorage.getItem(CLIENT_NAME_KEY) || "").trim();
  } catch (error) {
    return "";
  }
}

function setClientName(name) {
  const cleaned = String(name || "").trim().slice(0, 32);
  try {
    if (cleaned) localStorage.setItem(CLIENT_NAME_KEY, cleaned);
    else localStorage.removeItem(CLIENT_NAME_KEY);
  } catch (error) {
    /* 隐私模式下写不进去，不影响使用 */
  }
  renderClientName();
  return cleaned;
}

function renderClientName() {
  const input = $("#client-name");
  if (input && input.value !== clientName()) input.value = clientName();
  const badge = $("#client-name-badge");
  if (badge) {
    const name = clientName();
    badge.textContent = name ? `以「${name}」身份` : "未设置名字";
    badge.classList.toggle("warn", !name);
  }
}

/* 远程访问时显示"我叫什么"的入口。本机不需要（本机的记录本来就只有自己的），
   所以只在远程模式下出现，避免给单人使用添乱。 */
function syncClientNameVisibility(status) {
  const box = $("#client-name-box");
  if (!box) return;
  const show = Boolean(status && status.remote_mode && !status.local);
  box.classList.toggle("hidden", !show);
  renderClientName();
}

async function api(url, options = {}) {
  const name = clientName();
  // HTTP 头只允许 latin-1，中文名字（如「张三」）必须编码后才能发。
  // 不编码浏览器直接抛 TypeError: Failed to execute 'fetch'。
  const extra = name ? { "X-Client-Name": encodeURIComponent(name) } : {};
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...extra,
      ...(options.headers || {}),
    },
    ...options,
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    // 远程模式下 Cookie 过期或换了口令：直接把人送回口令框，不要只弹一句红字。
    if (response.status === 401 && body.code === "need_access_token") {
      showAccessGate();
      throw new Error("需要访问口令");
    }
    throw new Error(body.detail || `请求失败 (${response.status})`);
  }
  return body;
}

/* -- 远程访问口令（甲方案：一台主机跑服务，其余设备当浏览器客户端） ----- */
async function loadAccessStatus() {
  try {
    return await api("/api/access/status");
  } catch (_) {
    // 服务不可用时不要误锁界面，健康检查会提示连接问题。
    return { remote_mode: false, local: true, authenticated: true, required: false };
  }
}

function showAccessGate() {
  const gate = $("#access-gate");
  if (!gate) return;
  gate.classList.remove("hidden");
  document.body.classList.add("access-locked");
  const input = $("#access-token");
  if (input) {
    input.value = "";
    setTimeout(() => input.focus(), 60);
  }
}

function applyAccessStatus(status) {
  const gate = $("#access-gate");
  const badge = $("#remote-badge");
  if (status && status.required) {
    showAccessGate();
    return;
  }
  if (gate) gate.classList.add("hidden");
  document.body.classList.remove("access-locked");
  // 在别的设备上操作时给个明确标识，免得误以为服务跑在这台机器上。
  if (badge) badge.hidden = !(status && status.remote_mode && !status.local);
  // 后端说「不是本机」就整块隐藏，不做「可见但内容打码」——面板本身
  // （标题、地址行、口令提示）也是主机信息，远程设备连看都不该看到。
  state.isLocal = status ? status.local !== false : true;
  applyLocalOnlyVisibility();
  // 「你的名字」只在远程（他人共用）时出现：本机用不到，不该占位置。
  syncClientNameVisibility(status);
  renderAccessEndpoints(status);
}

/* 本机专属面板的显隐。
   涉及两块：
   - 「远程访问」面板：主机局域网 / Tailscale / 隧道地址 + 访问口令。
   - 「Taostats API key」面板：能看额度和改 key，等于管理面。
   远程设备只该看到「查询」相关的界面；管理入口留在主机上。
   注意后端也有一道闸（这些接口对非本机直接 403），这里只是不把它摆出来。 */
function applyLocalOnlyVisibility() {
  const hero = $("#hero-panel");
  if (hero) hero.classList.toggle("hidden", !state.isLocal);
  const keyPanel = $(".api-key-panel");
  if (keyPanel) keyPanel.classList.toggle("hidden", !state.isLocal);
  // key 状态串在扫描页「数据来源」那一行也有，远程同样改成中性文案。
  // （showTaostatsKeyStatus 随后会用同样口径覆盖，这里只是先把旧文案遮住。）
  if (!state.isLocal) {
    const status = $("#taostats-status");
    if (status && status.textContent.trim()) {
      status.textContent = state.taostatsConfigured ? "密钥已由主机配置" : "主机尚未配置密钥";
    }
  }
}

/* 页面顶部「远程访问」面板：地址一行一个，行尾带复制按钮。
   数据只在本机访问时才有（后端只对回环请求返回 endpoints），远程设备拿到的是
   空值 —— 别人的局域网地址和访问口令不该外泄。 */
/* 远程面板可折叠。折叠状态记在浏览器本地——天天用的人收起一次就够了，
   不该每次刷新都重新展开一遍。默认展开：第一次来的人得先看见地址。 */
const REMOTE_FOLD_KEY = "wallet-link-remote-folded";

function setRemoteFolded(folded, persist = true) {
  const body = $("#remote-body");
  const button = $("#remote-toggle");
  if (!body || !button) return;
  body.classList.toggle("hidden", folded);
  button.setAttribute("aria-expanded", folded ? "false" : "true");
  const text = button.querySelector(".remote-toggle-text");
  const chevron = button.querySelector(".remote-chevron");
  if (text) text.textContent = folded ? "展开" : "收起";
  // 箭头：展开时朝上（点它收起），折叠时朝下。
  if (chevron) chevron.textContent = folded ? "⌄" : "⌃";
  if (!persist) return;
  try {
    localStorage.setItem(REMOTE_FOLD_KEY, folded ? "1" : "0");
  } catch (error) {
    // 隐私模式下写不进去，不影响功能，只是刷新后恢复默认。
  }
}

function restoreRemoteFold() {
  let stored = null;
  try {
    stored = localStorage.getItem(REMOTE_FOLD_KEY);
  } catch (error) {
    stored = null;
  }
  // 手机屏幕窄且纵向本来就紧，远程面板默认收起，把首屏让给 key 面板和
  // 起始地址；用户点开过之后按他的选择走（stored 有值就以它为准）。
  const narrow = window.matchMedia("(max-width: 700px)").matches;
  const folded = stored === null ? narrow : stored === "1";
  setRemoteFolded(folded, false);
}

function renderAccessEndpoints(status) {
  const list = $("#access-list");
  const title = $("#remote-title");
  const note = $("#access-note");
  if (!list) return;
  const endpoints = (status && status.endpoints) || null;
  if (!endpoints) {
    // 远程设备 / 旧后端：只留一句说明，不显示空壳。
    list.innerHTML = "";
    if (title) title.textContent = status && status.remote_mode ? "远程访问中" : "本机使用中";
    if (note) {
      note.textContent = status && status.remote_mode && !status.local
        ? "你正在通过远程连接使用它。地址与口令只在主机本机可见。"
        : "远程地址、公网隧道和访问口令会显示在这里。";
    }
    return;
  }
  const items = endpoints.items || [];
  const token = endpoints.token || "";
  if (title) {
    title.textContent = endpoints.remote ? "远程访问已开启" : "仅本机可访问";
  }
  const rows = items.map((item, index) => {
    const id = `access-value-${index}`;
    const hint = item.hint ? `<small class="access-hint">${esc(item.hint)}</small>` : "";
    // 隧道网址最长、最需要完整可读，单独给个类让它独占整宽并换行。
    const extra = item.kind === "公网隧道" ? " access-row-tunnel" : "";
    return `<div class="access-row${extra}">
      <span class="access-kind">${esc(item.kind)}</span>
      <code class="access-value" id="${id}">${esc(item.value)}</code>
      <button class="access-copy" type="button" data-copy-value="${esc(item.value)}" title="复制这个地址">复制</button>
      ${hint}
    </div>`;
  });
  if (token) {
    rows.push(`<div class="access-row access-row-token">
      <span class="access-kind">访问口令</span>
      <code class="access-value" id="access-value-token">${esc(token)}</code>
      <button class="access-copy" type="button" data-copy-value="${esc(token)}" title="复制访问口令">复制</button>
      <small class="access-hint">别的设备第一次打开要输这个，记住 90 天</small>
    </div>`);
  }
  list.innerHTML = rows.join("");
  if (note) {
    note.textContent = endpoints.remote
      ? "上面任意一条都能打开。Tailscale 与 Funnel 地址固定；带 .ts.net 的公网入口任何人拿到都能开，别把口令外传。"
      : "当前只监听本机，外部设备连不上。要开放远程，点下面的「启动远程访问」。";
  }
  renderLaunchStatus(status && status.launch, endpoints);
}

/* 远程访问组件上的两个启动按钮（0.8.48 起不重启服务）。
   后端在运行时切换并把进度写进 logs/remote-launch.json；页面轮询
   /api/access/status 直到不再是 launching。另有 启动-公网分享.cmd 走
   Funnel，也会写同一个状态文件，面板底部据此显示「上次启动」。 */
let launchPolling = null;

function setLaunchButtonsDisabled(disabled) {
  ["#launch-remote", "#launch-tunnel"].forEach((selector) => {
    const button = $(selector);
    if (button) button.disabled = disabled;
  });
}

function renderLaunchStatus(launch, endpoints) {
  const label = $("#launch-status");
  if (!label) return;
  const busy = !!(launch && launch.state === "launching");
  setLaunchButtonsDisabled(busy);
  label.classList.remove("is-error", "is-ready");
  if (busy) {
    label.textContent = launch.message || "正在切换访问模式…";
    return;
  }
  if (launch && launch.state === "error") {
    label.textContent = launch.message || "启动失败";
    label.classList.add("is-error");
    return;
  }
  if (launch && launch.state === "ready") {
    label.textContent = `上次启动：${launch.message || "已就绪"}`;
    label.classList.add("is-ready");
    return;
  }
  const hasTunnel = ((endpoints && endpoints.items) || []).some(
    (item) => item.kind === "公网隧道"
  );
  label.textContent = hasTunnel
    ? "公网入口已就绪；Funnel 地址固定，Cloudflare 临时地址每次重启都会换。"
    : endpoints && endpoints.remote
      ? "当前已开放远程访问；要开公网入口点「启动公网隧道」。"
      : "当前仅本机可访问；点上面的按钮切换。";
}

async function pollLaunchResult(deadline, baseline) {
  if (Date.now() > deadline) {
    const label = $("#launch-status");
    if (label) {
      label.textContent = "等待超时：请查看 logs/remote-launch.log，或双击对应的启动脚本。";
      label.classList.remove("is-ready");
      label.classList.add("is-error");
    }
    setLaunchButtonsDisabled(false);
    return;
  }
  try {
    const status = await api("/api/access/status");
    // 服务自己上报的启动时间变了，就一定重启过了。这个判据不依赖启动器
    // 能否把 ready 写回状态文件——启动器被系统终止时，页面也能正常刷新。
    const restarted = !!(
      baseline && status.server_started_at && status.server_started_at !== baseline
    );
    if (restarted) {
      setLaunchButtonsDisabled(false);
      toast("服务已重启，页面即将刷新");
      setTimeout(() => location.reload(), 1000);
      return;
    }
    const launch = status && status.launch;
    renderLaunchStatus(launch, status && status.endpoints);
    if (launch && launch.state !== "launching") {
      setLaunchButtonsDisabled(false);
      if (launch.state === "ready") {
        toast("模式已切换，页面即将刷新");
        setTimeout(() => location.reload(), 1200);
      } else if (launch.state === "error") {
        toast("启动未完成，请看面板里的提示", true);
      }
      return;
    }
  } catch (_) {
    // 服务重启期间接口会短暂不可用，忽略这次，继续等下一轮。
  }
  launchPolling = setTimeout(() => pollLaunchResult(deadline, baseline), 2000);
}

async function launchAccessMode(mode) {
  const name = mode === "tunnel" ? "公网隧道" : "远程访问";
  // 0.8.48 起按钮不再重启服务，只是运行时打开远程开关 / 拉起隧道进程。
  const tip = mode === "tunnel"
    ? "将开启远程访问并建立公网隧道，约 10–60 秒拿到新网址；服务不会重启、页面不会断开。继续吗？"
    : "将开启远程访问（局域网 / Tailscale），服务不会重启、页面不会断开。继续吗？";
  if (!window.confirm(tip)) return;
  // 先记下当前服务的启动时间，重启后用它判断「服务确实换过了」。
  let baseline = null;
  try {
    const before = await api("/api/access/status");
    baseline = (before && before.server_started_at) || null;
  } catch (_) {
    baseline = null;
  }
  try {
    await api("/api/access/launch", {
      method: "POST",
      body: JSON.stringify({ mode }),
    });
  } catch (error) {
    toast(`启动失败：${error.message}`, true);
    return;
  }
  toast(`正在启动${name}…`);
  renderLaunchStatus(
    {
      state: "launching",
      message: mode === "tunnel" ? "正在建立公网隧道…" : "正在开启远程访问…",
    },
    null
  );
  if (launchPolling) clearTimeout(launchPolling);
  pollLaunchResult(Date.now() + 120000, baseline);
}

async function submitAccessToken() {
  const button = $("#access-login");
  const input = $("#access-token");
  const value = (input && input.value ? input.value : "").trim();
  if (!value) {
    toast("请输入访问口令", true);
    if (input) input.focus();
    return;
  }
  if (button) {
    button.disabled = true;
    button.textContent = "验证中…";
  }
  try {
    await api("/api/access/login", {
      method: "POST",
      body: JSON.stringify({ token: value }),
    });
    // 口令写进 Cookie 后整页重载，比逐个补调接口干净。
    location.reload();
  } catch (error) {
    toast(`进入失败：${error.message}`, true);
    if (button) {
      button.disabled = false;
      button.textContent = "进入";
    }
  }
}

/* -- 离线授权：未激活时只显示激活页，激活后页面右下角常驻团队水印 ------- */
async function loadLicenseStatus() {
  try {
    return await api("/api/license");
  } catch (_) {
    // 服务不可用时不要误锁界面，健康检查会提示连接问题。
    return { licensed: true, watermark: "" };
  }
}

function applyLicenseStatus(status) {
  const gate = $("#license-gate");
  const mark = $("#license-watermark");
  if (!status.licensed) {
    $("#license-machine").textContent = status.machine || "-";
    $("#license-reason").textContent = status.reason || "工具需要授权码才能使用。";
    gate.classList.remove("hidden");
    document.body.classList.add("license-locked");
    return;
  }
  gate.classList.add("hidden");
  document.body.classList.remove("license-locked");
  if (status.watermark) {
    mark.textContent = status.watermark;
    mark.title = `授权给 ${status.team}${status.expires ? `，到期 ${status.expires}` : "，长期有效"}`;
    mark.hidden = false;
  }
}

async function activateLicense() {
  const button = $("#license-activate");
  const token = $("#license-token").value.trim();
  if (!token) { toast("请先粘贴授权码。", true); return; }
  button.disabled = true;
  button.textContent = "校验中…";
  try {
    const data = await api("/api/license/activate", {
      method: "POST",
      body: JSON.stringify({ token }),
    });
    toast(`激活成功：${data.team}。正在重新加载…`);
    window.setTimeout(() => window.location.reload(), 600);
  } catch (error) {
    toast(`激活失败：${error.message}`, true);
    button.disabled = false;
    button.textContent = "激活";
  }
}

function navigate(view, updateHash = true) {
  document.querySelectorAll(".nav").forEach((button) => {
    button.classList.toggle("active", button.dataset.nav === view);
  });
  if (window.innerWidth <= 950) {
    document.querySelector(".nav.active")?.scrollIntoView({ block: "nearest", inline: "center" });
  }
  document.body.classList.toggle("event-view", view === "events");
  ["scan", "history", "library", "events", "shorts", "method", "release"].forEach((name) => {
    $(`#view-${name}`).classList.toggle("hidden", name !== view);
  });
  const eventFrame = $("#event-monitor-frame");
  if (view === "events" && eventFrame && !eventFrame.getAttribute("src")) {
    eventFrame.src = eventFrame.dataset.src || "/event-monitor?embed=1";
  }
  if (updateHash) {
    // 刷新或分享链接时仍停在同一页
    try {
      if (view === "scan") history.replaceState(null, "", location.pathname);
      else history.replaceState(null, "", `#${view}`);
    } catch (_) { /* 本地文件打开时忽略 */ }
  }
  if (view === "library") {
    loadLibrary();
    loadWatchStatus();
    // 停在地址库页时持续刷新自动入库状态：面板上的倒计时靠它校正基准，
    // 入库数涨了也能立刻刷新列表。切走页面就停，避免后台无意义轮询。
    scheduleWatchPolling(3000);
  } else {
    stopWatchPolling();
    // 倒计时是本地每秒跑的，切走页面就停，别留个空转的定时器。
    stopSweepTicker();
  }
  if (view === "history") loadHistory();
  if (view === "release") {
    loadVersionInfo();
    // 进这一页就顺手跑一次自检：升级后第一眼就能看到预置名单有没有生效。
    runDiagnose();
  }
}

// ---- 关联层级与扫描阈值（0.8.3） ----------------------------------------
// 层级上限从后端拿（默认 3、最高 10）。加起来一次，三处层级下拉一起重建：
// 最大层级 / 导出层级 / 结果表层级筛选 / 历史记录导出层级。
// 页面里不再写死 1/2/3，否则后端放到 10 级时用户只能选到 3 级。
function applyDepthOptions(maxDepth, defaultDepth) {
  const max = Math.min(20, Math.max(1, Number(maxDepth) || 10));
  const preset = Math.min(max, Math.max(1, Number(defaultDepth) || 3));
  state.maxDepth = max;
  state.defaultDepth = preset;

  const main = $("#depth");
  if (main) {
    const keep = Number(main.value);
    main.innerHTML = Array.from({ length: max }, (_, index) => (
      `<option value="${index + 1}">${index + 1} 级</option>`
    )).join("");
    main.value = String(Number.isFinite(keep) && keep >= 1 && keep <= max ? keep : preset);
  }
  // 导出层级 / 层级筛选：同样是「全部 + 1..N 级」。
  document.querySelectorAll("select[data-depth-options]").forEach((select) => {
    const keep = select.value || "all";
    const verb = select.dataset.depthLabel || "仅";
    select.innerHTML = `<option value="all">全部层级</option>` + Array.from(
      { length: max },
      (_, index) => `<option value="${index + 1}">${verb} ${index + 1} 级${verb === "仅" ? "关联" : ""}</option>`
    ).join("");
    select.value = [...select.options].some((option) => option.value === keep) ? keep : "all";
  });
  // 地址库关联明细检索的「最多跳数」「翻页上限」跟关联层级同一个天花板：
  // 层级放到 10 级，这里也就能选到 10 跳 / 10 页，不再是死写的 2/3 和 20。
  const hops = $("#interlink-hops");
  if (hops) {
    const keep = Number(hops.value);
    hops.innerHTML = Array.from(
      { length: max - 1 },
      (_, index) => {
        const value = index + 2;
        return `<option value="${value}">中间最多 ${value - 1} 个地址</option>`;
      }
    ).join("");
    hops.value = String(Number.isFinite(keep) && keep >= 2 && keep <= max ? keep : Math.min(preset, max));
  }
  const pages = $("#interlink-max-pages");
  if (pages) {
    pages.max = String(max);
    const keep = Number(pages.value);
    pages.value = String(Number.isFinite(keep) && keep >= 1 && keep <= max ? keep : Math.min(preset, max));
  }
  syncThresholdSaveState();
}

// 把本机已保存的三把金额尺填回输入框。用户没保存过时后端返回出厂值 1 / 1 / 0。
function applySavedThresholds(values) {
  const saved = {
    min_edge_tao: String(values?.min_edge_tao ?? "1"),
    min_total_tao: String(values?.min_total_tao ?? "1"),
    min_direct_tao: String(values?.min_direct_tao ?? "0"),
  };
  state.savedThresholds = saved;
  if ($("#min-edge")) $("#min-edge").value = saved.min_edge_tao;
  if ($("#min-total")) $("#min-total").value = saved.min_total_tao;
  if ($("#min-direct")) $("#min-direct").value = saved.min_direct_tao;
  syncThresholdSaveState();
}

// 输入框和已保存值不一致时把「保存阈值」标成待保存（描边强调色），
// 一致时灰下去，用户一眼能看出当前设置有没有落盘。
function syncThresholdSaveState() {
  const button = $("#save-thresholds");
  if (!button) return;
  const edge = String($("#min-edge")?.value ?? "").trim();
  const total = String($("#min-total")?.value ?? "").trim();
  const direct = String($("#min-direct")?.value ?? "").trim();
  const dirty = edge !== state.savedThresholds.min_edge_tao
    || total !== state.savedThresholds.min_total_tao
    || direct !== state.savedThresholds.min_direct_tao;
  button.classList.toggle("is-dirty", dirty);
  button.classList.remove("is-saved");
  button.textContent = dirty ? "保存阈值 *" : "保存阈值";
  button.title = dirty
    ? "当前阈值与本机保存的不一致，点一下保存；下次打开页面会自动填回这三个值。"
    : `当前阈值已保存到本机（1 级直连 ${state.savedThresholds.min_direct_tao} / 单边 ${state.savedThresholds.min_edge_tao} / 累计 ${state.savedThresholds.min_total_tao} TAO）。`;
}

async function saveScanThresholds() {
  const button = $("#save-thresholds");
  if (!button) return;
  const edge = String($("#min-edge")?.value ?? "").trim();
  const total = String($("#min-total")?.value ?? "").trim();
  const direct = String($("#min-direct")?.value ?? "").trim();
  // 三把尺都不允许负数；空值**不提交该字段**，后端保持上次保存的值。
  // 0.9.7 及以前空值被硬塞成 "1"，会把用户已保存的 10 / 50 悄悄冲掉。
  const bad = [edge, total, direct].find((value) => value !== "" && !(Number(value) >= 0));
  if (bad !== undefined) {
    toast("阈值只能填非负数字，例如 0、1、10、0.5。", true);
    return;
  }
  const body = {};
  if (edge !== "") body.min_edge_tao = edge;
  if (total !== "") body.min_total_tao = total;
  if (direct !== "") body.min_direct_tao = direct;
  button.disabled = true;
  try {
    const data = await api("/api/settings/scan-thresholds", {
      method: "POST",
      body: JSON.stringify(body),
    });
    applySavedThresholds(data);
    button.classList.add("is-saved");
    button.textContent = "已保存";
    toast(
      `阈值已保存到本机：1 级直连最低 ${data.min_direct_tao} TAO、单边最低 ${data.min_edge_tao} TAO、累计最低 ${data.min_total_tao} TAO；下次打开页面自动填回。`
    );
    window.setTimeout(syncThresholdSaveState, 1800);
  } catch (error) {
    toast(`阈值保存失败：${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}

async function loadOverview() {
  try {
    const data = await api("/api/overview");
    const index = data.index;
    // 层级上限由后端给（默认 3、最高 10）：三处层级下拉都按它生成，
    // 避免模板里写死 1/2/3 之后，后端放到 10 级页面却选不到。
    applyDepthOptions(data.max_depth, data.default_depth);
    applySavedThresholds(data.scan_thresholds);
    $("#health-dot").className = "dot ok";
    $("#health-text").textContent = "扫描服务已连接";
    $("#index-dot").className = "dot ok";
    $("#index-status").textContent = index.transfer_count ? "本地索引可查询" : "本地索引为空，可用 Taostats";
    $("#metric-transfers").textContent = number(index.transfer_count);
    $("#metric-range").textContent = index.first_block
      ? `${number(index.first_block)} – ${number(index.last_block)}`
      : "未采集";
    $("#metric-cursor").textContent = index.cursor_block ? number(index.cursor_block) : "未建立";
    if (!$("#seed").value && data.default_seed) {
      $("#seed").value = data.default_seed;
      if (window.revealSeedTail) window.revealSeedTail($("#seed"));
    }
    // 先取池状态再渲染：`showTaostatsKeyStatus` 会用 keyPool.length 拼文案。
    await loadKeyPool();
    showTaostatsKeyStatus(data.taostats_configured, data.taostats_key_storage);
    const usage = data.api_usage || {};
    $("#usage-today").textContent = number(usage.today);
    $("#usage-month").textContent = number(usage.month);
    $("#usage-total").textContent = number(usage.total);
    $("#usage-limit").textContent = usage.monthly_limit == null ? "未设置" : number(usage.monthly_limit);
    $("#usage-remaining").textContent = usage.monthly_remaining == null ? "未设置" : number(usage.monthly_remaining);
    $("#usage-note").textContent = `${usage.counting_scope || "统计本机实际发起的 Taostats 网络请求"}；免费档按 credits 计费，参考上限不等同账号精确剩余次数。`;
    if (index.jobs && index.jobs[0] && index.jobs[0].error) {
      toast(`索引任务失败：${index.jobs[0].error}`, true);
    }
  } catch (error) {
    $("#health-dot").className = "dot bad";
    $("#health-text").textContent = "扫描服务不可用";
    $("#index-dot").className = "dot bad";
    $("#index-status").textContent = "服务不可用";
    toast(error.message, true);
  }
}

function renderReleaseNotes(data) {
  const currentVersion = String(data.version || "").trim();
  const running = String(data.running_version || currentVersion).trim();
  // 只 git pull 不重启时，磁盘上的 VERSION 已经是新的，进程还是旧的。
  // 这种情况必须显眼提示，否则会误以为升级成功、只是功能没生效。
  const stale = Boolean(data.stale) && running !== currentVersion;
  const footer = $("#app-version");
  if (footer) {
    // 版本号挪到侧栏底部了，空间窄，平时只显示 "v0.9.2"；
    // 但「磁盘已更新、进程还是旧的」必须说清楚，不能缩成一个数字。
    footer.textContent = stale
      ? `v${running} → 需重启（磁盘已 ${currentVersion}）`
      : currentVersion
        ? `v${currentVersion}`
        : "版本未知";
    footer.classList.toggle("version-stale", stale);
    footer.title = stale
      ? `磁盘上的 VERSION 已是 ${currentVersion}，但服务还在跑 ${running}；停下来重新启动才会生效。`
      : currentVersion
        ? `当前运行版本 ${currentVersion}`
        : "未能读取版本号";
  }
  const banner = $("#version-stale-banner");
  if (banner) {
    banner.classList.toggle("hidden", !stale);
    if (stale) {
      banner.innerHTML = `<b>代码已更新到 ${esc(currentVersion)}，但服务还在跑 ${esc(running)}</b><span>双击「停止.cmd」关掉旧进程，再双击「启动.cmd」重新启动；只刷新浏览器不会加载新代码。重启后预置验证者名单会自动写进地址库。</span><button class="ghost" id="rerun-diagnose" type="button">重启后再自检</button>`;
      const again = $("#rerun-diagnose");
      if (again) again.addEventListener("click", runDiagnose);
    }
  }
  const entries = Array.isArray(data.entries) ? data.entries : [];
  if (!entries.length) {
    $("#release-list").innerHTML = '<div class="placeholder">暂无更新日志。</div>';
    return;
  }
  $("#release-list").innerHTML = entries.map((entry) => {
    const current = entry.version === currentVersion ? '<span class="tag">当前版本</span>' : "";
    const changes = (entry.changes || []).length
      ? `<ul>${entry.changes.map((change) => `<li>${esc(change)}</li>`).join("")}</ul>`
      : "<p>本版本暂无详细变更说明。</p>";
    return `<article class="release-entry${entry.version === currentVersion ? " current" : ""}"><div class="release-heading"><h3>v${esc(entry.version)} · ${esc(entry.title)}</h3><div class="release-meta">${esc(entry.date)} ${current}</div></div>${changes}</article>`;
  }).join("");
}

async function loadVersionInfo() {
  try {
    renderReleaseNotes(await api("/api/version"));
  } catch (error) {
    $("#app-version").textContent = "版本读取失败";
    $("#release-list").innerHTML = `<div class="placeholder">更新日志加载失败：${esc(error.message)}</div>`;
  }
}

/* -- 环境自检：版本 / 预置名单文件 / 落库情况 / API key -------------------
   「同步还是失败」「地址库里没有预置地址」这两类问题在旧版界面表现一样，
   只能靠猜。这里把判断依据直接摊开：失败项给出这一步该做什么。 */
const DIAGNOSE_MARK = {
  pass: { text: "正常", cls: "ok" },
  warn: { text: "提醒", cls: "warn" },
  fail: { text: "未通过", cls: "bad" },
};

function renderDiagnose(report) {
  const list = $("#diagnose-list");
  const summary = $("#diagnose-summary");
  if (!list) return;
  const checks = Array.isArray(report.checks) ? report.checks : [];
  const overall = DIAGNOSE_MARK[report.status] || DIAGNOSE_MARK.warn;
  if (summary) {
    summary.className = `diagnose-summary ${overall.cls}`;
    summary.textContent = report.ok
      ? `全部通过 · 版本 ${report.version} · 预置验证者 ${report.snapshot?.count ?? 0} 条（pid ${report.pid}）`
      : `${report.failed} 项未通过 · 版本 ${report.version} · pid ${report.pid}`;
  }
  list.innerHTML = checks
    .map((item) => {
      const mark = DIAGNOSE_MARK[item.status] || DIAGNOSE_MARK.warn;
      const hint = item.hint && item.status !== "pass"
        ? `<div class="diagnose-hint">处理建议：${esc(item.hint)}</div>`
        : "";
      return `<div class="diagnose-item ${mark.cls}"><div class="diagnose-head"><span class="diagnose-mark">${mark.text}</span><b>${esc(item.title)}</b></div><div class="diagnose-detail">${esc(item.detail)}</div>${hint}</div>`;
    })
    .join("");
}

async function runDiagnose() {
  const button = $("#run-diagnose");
  if (!button) return;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "检查中…";
  try {
    const report = await api("/api/diagnose");
    renderDiagnose(report);
    if (!report.ok) toast("自检发现未通过项，按提示处理后重新启动服务。", true);
  } catch (error) {
    toast(`环境自检失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

// 交易所人工结论：确认 / 否定 / 重置三态都能改，判错了随时可以改回来。
// 官方交易所名单（系统同步）来的地址判定固定，只显示锁定标记，不给改判入口。
function isOfficialExchangeRow(row) {
  if (row && row.exchange_locked) return true;
  const source = String((row && (row.library_source || row.source)) || "");
  return source.startsWith("taostats:") || source.startsWith("builtin:");
}

// 交易所身份可能追加在多分类里（例如「大V + EXCHANGE」），不只看主分类。
function isLibraryExchangeRow(row) {
  const names = [row.category, ...(row.categories || [])]
    .map((value) => String(value || "").toUpperCase());
  return names.includes("EXCHANGE");
}

function librarySourceCell(row) {
  if (row.builtin_locked) {
    return `<span class="tag" title="来源：${esc(row.source || "")}（随版本预置，不能删除或改分类）">内置固定</span>`;
  }
  if (row.exchange_locked) {
    return `<span class="tag" title="来源：${esc(row.source || "")}">官方交易所名单</span>`;
  }
  return esc(row.source || "-");
}

function exchangeDecisionControl(row) {
  const categoryNames = [row.library_category, ...(row.library_categories || [])]
    .map((value) => String(value || "").toUpperCase());
  const tracked = categoryNames.includes("EXCHANGE");
  const rejected = tracked && Boolean(row.exchange_rejected);
  const confirmed = tracked && Boolean(row.exchange_confirmed) && !rejected;
  const address = esc(row.address);
  // 官方名单同步来的地址判定固定：放在最前面判断，避免“大V + EXCHANGE”
  // 这种主分类不是 EXCHANGE 的地址漏出“标为交易所”按钮。
  if (isOfficialExchangeRow(row)) {
    const builtin = String(row.library_source || row.source || "").startsWith("builtin:");
    return `<div class="exchange-decision"><span class="tag" title="${builtin ? "来自内置固定名单（随版本预置），判定固定，不能人工改判" : "来自官方交易所名单（系统同步），判定固定，不能人工改判"}">${builtin ? "内置固定" : "官方交易所"} · 不可改判</span></div>`;
  }
  const btn = (decision, text, title, css = "ghost") =>
    `<button class="${css} note-save" data-exchange-decision="${decision}" data-address="${address}" title="${esc(title)}" type="button">${text}</button>`;
  const reset = btn("reset", "重置为待确认", "清除人工结论，回到“疑似交易所（待确认）”");
  if (confirmed) {
    return `<div class="exchange-decision"><span class="tag">已确认交易所</span>${btn("reject", "改为否定", "判错了？改成否定，该地址不再进入交易所过滤")}${reset}</div>`;
  }
  if (rejected) {
    return `<div class="exchange-decision"><span class="tag warn">已否定交易所</span>${btn("confirm", "改为交易所", "判错了？改成确认：刷新后作为关联终点，不再向下扩展", "secondary")}${reset}</div>`;
  }
  if (tracked) {
    return `<div class="exchange-decision"><span class="tag warn">待人工确认</span>${btn("confirm", "确认交易所", "确认后作为关联终点，刷新后不再向下扩展", "secondary")}${btn("reject", "否定交易所", "否定后不会再被列为交易所候选")}</div>`;
  }
  return `<div class="exchange-decision">${btn("confirm", "标为交易所", "公共地址或未录入的交易所？标记后刷新，其下游只经由它连通的地址会自动移除")}</div>`;
}

function isLibraryPublicRow(row) {
  const names = [
    row.library_category,
    row.category,
    ...(row.library_categories || []),
    ...(row.categories || []),
  ].map((value) => String(value || "").toUpperCase());
  return names.includes("PUBLIC");
}

// 公共地址：中转 / 发币池 / 公共充值地址这类会和大量不确定钱包往来的地址。
// 与交易所同性质，标记后查询时作为关联终点，查到即截止。
function publicDecisionControl(row) {
  const address = esc(row.address);
  if (isLibraryPublicRow(row)) {
    return `<span class="tag public-tag" title="人工标记的公共地址：与交易所同性质，查到即截止，不再向下扩展">公共地址</span><button class="ghost note-save" data-public-decision="unmark" data-address="${address}" title="取消公共地址标记：只移除 PUBLIC 分类，不影响原有分类" type="button">取消公共标记</button>`;
  }
  return `<button class="ghost note-save" data-public-decision="mark" data-address="${address}" title="公共地址（中转、发币池、公共充值地址等）会和大量不确定钱包往来；标记后作为关联终点，查到即截止，刷新后其下游不再展开" type="button">标为公共地址</button>`;
}

function isLibraryValidatorRow(row) {
  const names = [
    row.library_category,
    row.category,
    ...(row.library_categories || []),
    ...(row.categories || []),
  ].map((value) => String(value || "").toUpperCase());
  return names.includes("VALIDATOR");
}

// 验证者：与交易所、公共地址同性质——查到即截止，不再向下扩展。
// 用户明确要求过：会终止关联的只有交易所 / 验证者 / 公共地址这三类，
// 下结论即移出用户自建库，以后关联到别的库再单独加回去。
function validatorDecisionControl(row) {
  const address = esc(row.address);
  if (isLibraryValidatorRow(row)) {
    return `<button class="ghost note-save" data-validator-decision="unmark" data-address="${address}" title="取消验证者标记：只移除 VALIDATOR 分类，不影响原有分类" type="button">取消验证者标记</button>`;
  }
  return `<button class="ghost note-save" data-validator-decision="mark" data-address="${address}" title="验证者地址会和大量委托往来；标记后作为关联终点，查到即截止，刷新后其下游不再展开" type="button">标为验证者</button>`;
}

const STRENGTH_CLASS = { "极强": "s4", "强": "s3", "中": "s2", "弱": "s1", "未知": "s0" };

// 强度的数值等级：筛选与排序都按它算，避免各写一套映射。
const STRENGTH_RANK = { "极强": 4, "强": 3, "中": 2, "弱": 1, "未知": 0 };

function strengthOf(row) {
  const label = String(row?.strength || "").trim() || fallbackStrength(row);
  return Object.prototype.hasOwnProperty.call(STRENGTH_RANK, label) ? label : "未知";
}

function strengthRank(row) {
  return STRENGTH_RANK[strengthOf(row)] ?? 0;
}

// 筛选门槛（含该等级本身）：强及以上 ≥3、中及以上 ≥2、含弱 ≥1。
const STRENGTH_FLOOR = { strong: 3, mid: 2, weak: 1 };

function rowPassesStrengthFilter(row, floor) {
  if (!floor) return true;
  return strengthRank(row) >= floor;
}

// 老版本存下的历史结果没有 strength 字段，这里按同一套规则现算一份，
// 保证「查看记录」打开时也有强度标签（不影响排序顺序）。
function fallbackStrength(row) {
  const amount = Number(row.total_tao || 0);
  const depth = Number(row.depth || 1);
  let tier = amount >= 1000 ? 4 : amount >= 100 ? 3 : amount >= 30 ? 2 : amount > 0 ? 1 : 0;
  if (tier >= 1 && Number(row.tx_count || 0) >= 3 && tier < 4) tier += 1;
  if (depth >= 2) tier = Math.max(1, tier - 1);
  return { 4: "极强", 3: "强", 2: "中", 1: "弱", 0: "未知" }[tier];
}

function strengthBadge(row) {
  const label = String(row.strength || "").trim() || fallbackStrength(row);
  const cls = STRENGTH_CLASS[label] || "s0";
  const reason = row.strength_reason || "按累计转账金额与跳数推算（旧记录没有保存强度依据）";
  return `<span class="strength-badge ${cls}" title="${esc(reason)}">${esc(label)}</span>`;
}

// 余额取值：优先用「含质押总余额」（前台可见页按需查到的），退回链上自由余额。
// 未获取的返回 null —— 排序排最后、过滤时保留，避免误删。
function balanceValueOf(row) {
  const total = state.balanceTotalCache[row.address];
  if (total !== undefined && total !== null && String(total).trim() !== "") {
    const value = Number(total);
    if (Number.isFinite(value)) return value;
  }
  const raw = row.balance_tao;
  if (raw === null || raw === undefined || String(raw).trim() === "") return null;
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

function balanceCellHtml(row) {
  const cached = state.balanceTotalCache[row.address];
  const hasTotal = cached !== undefined && cached !== null && String(cached).trim() !== "";
  const value = balanceValueOf(row);
  const text = value === null ? "未获取" : formatTao(value);
  const label = hasTotal ? "含质押总余额" : "链上可用余额";
  const title = hasTotal
    ? "Taostats 含质押总余额（自由+质押），当前页按需查询"
    : "链上 System.Account 可用余额；当前页会按需补查含质押总余额";
  return `<span class="balance-cell${value === null ? " balance-missing" : ""}" title="${esc(title)}">${esc(text)}${hasTotal ? '<span class="balance-staked-dot" title="含质押总额"></span>' : ""}</span><small class="balance-kind">${label}</small>`;
}

function relatedTable(rows) {
  if (!rows.length) return '<div class="placeholder">没有达到过滤条件的关联地址。</div>';
  return `<table><thead><tr><th>关联钱包地址</th><th class="balance-head"><button class="balance-sort${state.balanceSort ? " active" : ""}" data-sort-balance type="button" aria-label="按地址余额排序" title="点击切换排序：高到低 → 低到高 → 默认顺序（未获取排最后）">当前余额 TAO<span class="sort-arrow">${state.balanceSort === "desc" ? "↓" : state.balanceSort === "asc" ? "↑" : "↕"}</span></button></th><th>层级</th><th class="strength-head"><button class="strength-sort${state.strengthSort ? " active" : ""}" data-sort-strength type="button" aria-label="按关联强度排序" title="点击切换排序：高到低 → 低到高 → 默认顺序">关联强度<span class="sort-arrow">${state.strengthSort === "desc" ? "↓" : state.strengthSort === "asc" ? "↑" : "↕"}</span></button></th><th>流入 TAO</th><th>流出 TAO</th><th>累计转账 TAO</th><th>地址库</th><th>备注</th></tr></thead><tbody>${rows.map((row) => {
    const role = row.address_role
      ? `<span class="tag role-tag" title="${esc(row.role_reason || "")}">${esc(row.address_role)}</span>`
      : "";
    const library = row.match
      ? `<span class="tag warn">${esc(libraryName(row.library_label, row.library_category))}</span>`
      : "-";
    // 「标为交易所」对所有关联地址开放：公共地址或未录入系统的交易所地址，
    // 标记后其下游只经由它连通的地址会在刷新后自动消失。已下结论的地址也保留
    // 改判入口，避免一次误点后无法纠正。
    const exchangeActions = exchangeDecisionControl(row);
    // 每一级关联都展示「路径明细」：1 级是一笔直达转账，2 级及以上是逐笔链路。
    const pathButton = (row.path_transfers || []).length >= 1
      ? `<button class="ghost note-save" data-path-toggle="${esc(row.address)}" type="button" title="从起始地址到该地址的逐笔转账记录">路径明细</button>`
      : "";
    const removeButton = `<button class="ghost copy-address remove-relation" data-remove-relation="${esc(row.address)}" title="确认非同一人？移除后点「刷新结果」，这条线索的下游地址也会一并消失" type="button">移除关联</button>`;
    const strength = strengthBadge(row);
    return `<tr data-related-address="${esc(row.address)}"><td class="address related-address-cell"><div class="address-main">${addressLink(row.address, shortAddr(row.address))}<button class="ghost copy-address" data-copy-address="${esc(row.address)}" title="复制完整地址" type="button">复制</button>${removeButton}${role}</div></td><td class="amount">${balanceCellHtml(row)}</td><td><span class="depth-cell">${row.depth}${pathButton}</span></td><td>${strength}</td><td class="amount">${esc(formatTao(row.incoming_tao))}</td><td class="amount">${esc(formatTao(row.outgoing_tao))}</td><td class="amount">${esc(formatTao(row.total_tao))}</td><td><div class="library-decision-cell">${library}${exchangeActions}${publicDecisionControl(row)}${validatorDecisionControl(row)}</div></td><td><div class="note-editor"><textarea data-relation-note-input placeholder="备注此地址" maxlength="2000">${esc(row.library_note || "")}</textarea><button class="ghost note-save" data-save-relation-note type="button">保存备注</button></div></td></tr>`;
  }).join("")}</tbody></table>`;
}

// 路径明细里的地址跟主表统一成头 4 + 尾 4，全站只有 shortAddr 一处截断规则。
// 早期这里单独用头6尾6（想着明细列宽更宽、更好比对），但同一屏里主表头4尾4、
// 明细头6尾6 会让人以为是两个不同地址，统一成一套更好认。
function pathAddr(value) {
  return shortAddr(value);
}

function pathDetailRowHtml(row) {
  const hops = row.path_transfers || [];
  const seedAddress = state.lastResult?.seed || "";
  // 每跳压成一行：跳号徽标 / 路径（地址 → 地址）/ 流向+类型 / 金额 / 时间 / 区块。
  // 原来「第 N 跳」「子网 stake 转移 · 子网 14」「对方转入」这类长中文把行撑到两行高，
  // 六列加起来又抢不过浏览器的自动列宽，导致「跳数」空占半个表格、地址却被压到换行。
  const body = hops.map((hop, index) => {
    const isStake = hop.edge_type === "stake_transfer";
    const kind = isStake ? "stake" : "转账";
    const netuid = isStake && hop.netuid != null ? `<b>#${esc(hop.netuid)}</b>` : "";
    // 按「起始地址 → 当前地址」的方向展示：原始转账可能是对方转入，
    // 直接铺 from→to 会让路径看起来从别的地址起步。
    const from = hop.path_from || hop.from_address;
    const to = hop.path_to || hop.to_address;
    const flow = hop.direction === "in" ? "转入" : hop.direction === "out" ? "转出" : "";
    const flowTag = flow
      ? `<span class="path-flow ${hop.direction === "in" ? "is-in" : "is-out"}" title="${hop.direction === "in" ? "这笔转账是对方转入中间地址（资金流向与路径方向相反）" : "这笔转账是从中间地址向外转出（资金流向与路径方向一致）"}">${flow}</span>`
      : '<span class="path-flow is-none">—</span>';
    return `<tr><td class="path-hop"><span>${index + 1}</span></td><td class="path-way"><div class="path-way-inner">${addressLink(from, pathAddr(from))}<span class="path-arrow">→</span>${addressLink(to, pathAddr(to))}</div></td><td class="path-kind-cell">${flowTag}<span class="path-kind${isStake ? " is-stake" : ""}">${kind}${netuid}</span></td><td class="amount">${esc(formatTao(hop.amount_tao))}</td><td class="mono path-time">${esc(historyTime(hop.timestamp))}</td><td class="mono path-block">${esc(hop.block_number)}</td></tr>`;
  }).join("");
  const seedLabel = seedAddress
    ? `<code>${esc(shortAddr(seedAddress))}</code><span class="path-arrow">→</span><code>${esc(shortAddr(row.address))}</code>`
    : `<code>${esc(shortAddr(row.address))}</code>`;
  // 收起入口给两处：头部右侧一个（一直可见），明细超过 3 跳时底部再补一个——
  // 长路径要滚到底才能回头关掉，底部没有按钮就得滚回顶部。
  const footButton = hops.length > 3
    ? `<div class="path-detail-foot"><button class="ghost path-collapse" data-path-toggle="${esc(row.address)}" type="button" title="收起这条路径明细，回到关联地址列表">收起明细</button></div>`
    : "";
  return `<tr class="path-detail-row" data-path-detail="${esc(row.address)}"><td colspan="9"><div class="path-detail"><div class="path-detail-head"><span class="path-detail-title">${seedLabel}<span class="path-detail-count">${hops.length} 笔</span></span><button class="ghost path-collapse" data-path-toggle="${esc(row.address)}" type="button" title="收起这条路径明细，回到关联地址列表">收起明细</button></div><div class="path-scroll"><table class="path-table"><thead><tr><th class="c-hop">跳</th><th class="c-way">路径（起始地址 → 当前地址）</th><th class="c-kind">流向 / 类型</th><th class="c-amount">金额 TAO</th><th class="c-time">时间（北京）</th><th class="c-block">区块</th></tr></thead><tbody>${body}</tbody></table></div>${footButton}</div></td></tr>`;
}

function togglePathDetail(address) {
  const target = document.querySelector(`tr[data-related-address="${CSS.escape(address)}"]`);
  if (!target) return;
  const existing = target.nextElementSibling;
  if (existing && existing.classList.contains("path-detail-row")) {
    existing.remove();
    // 收起后清掉展开态：按钮回到「路径明细」的中性外观，行也不再高亮。
    const button = target.querySelector("[data-path-toggle]");
    if (button) {
      button.textContent = "路径明细";
      button.classList.remove("is-open");
      button.setAttribute("aria-expanded", "false");
    }
    target.classList.remove("path-open");
    return;
  }
  const row = (state.lastResult?.related || []).find((item) => item.address === address);
  if (!row || !(row.path_transfers || []).length) return;
  target.insertAdjacentHTML("afterend", pathDetailRowHtml(row));
  // 展开态用强调色标记：一眼能看出哪一行展开了，按钮也从描边变成实心。
  const button = target.querySelector("[data-path-toggle]");
  if (button) {
    button.textContent = "收起明细";
    button.classList.add("is-open");
    button.setAttribute("aria-expanded", "true");
  }
  target.classList.add("path-open");
}

// -- 金额筛选：按流入/流出 TAO 过滤掉金额很小的“轻微关联” ------------------
// 只在前端过滤已有结果，不重新查询、不消耗 API；口径与表格里的金额列一致。
const AMOUNT_FILTER_KEY = "wb.relatedAmountFilter";

function loadAmountFilter() {
  try {
    const saved = JSON.parse(window.localStorage.getItem(AMOUNT_FILTER_KEY) || "null");
    if (!saved || typeof saved !== "object") return;
    const modes = ["off", "either", "incoming", "outgoing", "total", "both"];
    if (modes.includes(saved.mode)) state.amountFilter.mode = saved.mode;
    state.amountFilter.min = saved.min === 0 || saved.min ? String(saved.min) : "";
  } catch (error) {
    /* 隐私模式下 localStorage 不可用，保持默认“不限”。 */
  }
}

function saveAmountFilter() {
  try {
    window.localStorage.setItem(AMOUNT_FILTER_KEY, JSON.stringify(state.amountFilter));
  } catch (error) {
    /* 存不了就只在本次会话生效。 */
  }
}

const BALANCE_FILTER_KEY = "wb.relatedBalanceFilter";
function loadBalanceFilter() {
  try {
    const saved = JSON.parse(window.localStorage.getItem(BALANCE_FILTER_KEY) || "null");
    if (saved && typeof saved === "object") {
      state.balanceFilterMin = saved.min === 0 || saved.min ? String(saved.min) : "";
    }
  } catch (error) { /* 隐私模式忽略 */ }
  if ($("#related-balance-min")) $("#related-balance-min").value = state.balanceFilterMin;
}
function saveBalanceFilter() {
  try {
    window.localStorage.setItem(BALANCE_FILTER_KEY, JSON.stringify({ min: state.balanceFilterMin }));
  } catch (error) { /* 隐私模式忽略 */ }
}

function amountMinValue() {
  const value = Number(String(state.amountFilter.min ?? "").replace(/,/g, "").trim());
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function amountFilterActive() {
  return state.amountFilter.mode !== "off" && amountMinValue() > 0;
}

const AMOUNT_MODE_LABELS = {
  either: "流入或流出",
  incoming: "流入",
  outgoing: "流出",
  total: "累计",
  both: "流入且流出",
};

function amountModeLabel(mode = state.amountFilter.mode) {
  return AMOUNT_MODE_LABELS[mode] || "金额";
}

function rowAmounts(row) {
  const incoming = Number(row?.incoming_tao) || 0;
  const outgoing = Number(row?.outgoing_tao) || 0;
  const rawTotal = Number(row?.total_tao);
  return { incoming, outgoing, total: Number.isFinite(rawTotal) ? rawTotal : incoming + outgoing };
}

// 通过筛选 = 该地址的金额达到阈值（“隐藏低于阈值的轻微关联”）。
function rowPassesAmountFilter(row) {
  if (!amountFilterActive()) return true;
  const min = amountMinValue();
  const { incoming, outgoing, total } = rowAmounts(row);
  switch (state.amountFilter.mode) {
    case "incoming":
      return incoming >= min;
    case "outgoing":
      return outgoing >= min;
    case "total":
      return total >= min;
    case "both":
      return incoming >= min && outgoing >= min;
    case "either":
    default:
      return Math.max(incoming, outgoing) >= min;
  }
}

function syncAmountFilterControls() {
  const mode = $("#related-amount-mode");
  const min = $("#related-amount-min");
  if (mode) mode.value = state.amountFilter.mode;
  if (min) min.value = state.amountFilter.min;
  const reset = $("#related-amount-reset");
  if (reset) reset.disabled = !state.amountFilter.mode || state.amountFilter.mode === "off";
}

const PAGE_SIZES = [10, 20, 50, 100];

try {
  const savedPageSize = Number(window.localStorage.getItem("wb.relatedPageSize"));
  if (PAGE_SIZES.includes(savedPageSize)) state.pageSize = savedPageSize;
} catch (error) {
  /* 隐私模式下 localStorage 不可用时用默认 10 条。 */
}

// 层级 / 手动移除 / 交易所剪枝：不涉及金额的基础可见集合。
function relatedBaseRows() {
  const allRows = state.lastResult?.related || [];
  const floor = STRENGTH_FLOOR[state.strengthFilter] || 0;
  return allRows.filter((row) => {
    if (state.depthFilter !== "all" && String(row.depth) !== state.depthFilter) return false;
    // 强度筛选与层级筛选同口径：都是"基础可见集合"，建库与导出共用。
    if (!rowPassesStrengthFilter(row, floor)) return false;
    if (state.removedAddresses.has(row.address)) return false;
    if (state.exchangePruned.has(row.address)) return false;
    return true;
  });
}

// 余额过滤：低于阈值的地址隐藏；余额未获取（null）保留，避免误删。
function balanceFilterMinValue() {
  const value = Number(String(state.balanceFilterMin ?? "").replace(/,/g, "").trim());
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function balanceFilterActive() {
  return balanceFilterMinValue() > 0;
}

function rowPassesBalanceFilter(row) {
  if (!balanceFilterActive()) return true;
  const value = balanceValueOf(row);
  return value === null || value >= balanceFilterMinValue();
}

function relatedVisibleRows() {
  const base = relatedBaseRows().filter(rowPassesAmountFilter).filter(rowPassesBalanceFilter);
  if (state.balanceSort) return sortByBalance(base);
  return sortByStrength(base);
}

// 强度排序：只在表格显示层做，不改 state.lastResult 的原始顺序，
// 所以关掉排序后立刻回到后端给的顺序（层级越浅越靠前）。
function sortByStrength(rows) {
  const dir = state.strengthSort;
  if (!dir) return rows;
  const sign = dir === "asc" ? 1 : -1;
  // 同级里保持原有顺序（稳定排序），避免同强度地址来回跳。
  return [...rows].sort((a, b) => sign * (strengthRank(a) - strengthRank(b)));
}

// 余额排序：未获取（null）永远排最后，不受升/降向影响；
// 其余按余额数值排序，同级保持原有顺序。
function sortByBalance(rows) {
  const dir = state.balanceSort;
  if (!dir) return rows;
  const sign = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const av = balanceValueOf(a);
    const bv = balanceValueOf(b);
    if (av === null && bv === null) return 0;
    if (av === null) return 1;
    if (bv === null) return -1;
    return sign * (av - bv);
  });
}

// 余额排序与强度排序互斥：切一个就清另一个，避免两套顺序叠加看不懂。
function setBalanceSort(dir) {
  state.balanceSort = state.balanceSort === dir ? null : dir;
  if (state.balanceSort) state.strengthSort = null;
}

function setStrengthSort(dir) {
  state.strengthSort = state.strengthSort === dir ? null : dir;
  if (state.strengthSort) state.balanceSort = null;
}

function renderAmountFilterHint(total, visible) {
  const hint = $("#related-filter-hint");
  if (!hint) return;
  const hidden = total - visible;
  if (!amountFilterActive()) {
    hint.classList.add("hidden");
    hint.textContent = "";
    return;
  }
  const min = amountMinValue();
  const minText = Number.isInteger(min) ? number(min) : String(min);
  const parts = [`金额筛选：${amountModeLabel()} ≥ ${minText} TAO`];
  parts.push(hidden > 0 ? `已隐藏 ${number(hidden)} 条轻微关联（显示 ${number(visible)} / ${number(total)} 条）` : `当前 ${number(visible)} 条都已达标，没有隐藏`);
  parts.push("只影响表格显示与「导出地址 TXT」，不重新查询");
  hint.textContent = parts.join("；");
  hint.classList.remove("hidden");
}

/* 强度筛选提示。与金额提示分开显示：两者都会缩小可见集合，
   混在一行里"总条数"到底指扣掉哪个之前会让人算不清。 */
function renderStrengthFilterHint(visibleCount) {
  const box = $("#related-strength-hint");
  if (!box) return;
  const floor = STRENGTH_FLOOR[state.strengthFilter] || 0;
  if (!floor) {
    box.classList.add("hidden");
    box.textContent = "";
    return;
  }
  const total = (state.lastResult?.related || []).length;
  box.textContent =
    `强度筛选：${strengthLabelOf(floor)}；当前显示 ${number(visibleCount)} 条（全部 ${number(total)} 条）。` +
    "只影响表格显示、建库与导出，不重新查询。";
  box.classList.remove("hidden");
}

// 当前可见页按需补查「含质押总余额」：只查缓存里没有的地址，走 Taostats
// 5 分钟缓存，未配置 key / 限流时对应地址返回 null，保留链上余额显示。
let balanceTotalsInFlight = false;
async function loadVisibleBalanceTotals(rows) {
  if (!rows || !rows.length || balanceTotalsInFlight) return;
  const pending = rows
    .map((row) => row.address)
    .filter((address) => address && !Object.prototype.hasOwnProperty.call(state.balanceTotalCache, address));
  if (!pending.length) return;
  balanceTotalsInFlight = true;
  try {
    const data = await api("/api/relations/balances", {
      method: "POST",
      body: JSON.stringify({ addresses: pending }),
    });
    const balances = data?.balances || {};
    for (const address of pending) {
      state.balanceTotalCache[address] = Object.prototype.hasOwnProperty.call(balances, address)
        ? balances[address]
        : null;
    }
    // 只更新余额单元格和排序，不整表重渲染（避免丢失备注输入与滚动位置）。
    for (const row of rows) {
      const cell = document.querySelector(`tr[data-related-address="${CSS.escape(row.address)}"] td.amount`);
      if (cell) cell.innerHTML = balanceCellHtml(row);
    }
    if (state.balanceSort) refreshRelatedTable();
  } catch (error) {
    // 查询失败不破坏结果：这些地址标记为 null，下次翻页还能重试。
    for (const address of pending) state.balanceTotalCache[address] = null;
  } finally {
    balanceTotalsInFlight = false;
  }
}

function refreshRelatedTable() {
  const baseRows = relatedBaseRows();
  // 必须走 relatedVisibleRows()：它在金额筛选之后再做强度排序。
  // 直接用 baseRows.filter(...) 会绕过排序，点了表头顺序不变。
  const visible = relatedVisibleRows();
  // 建库提示按"当前条件"算，筛选一变就得跟着变，否则提示数量会和实际导入不一致。
  updateBookHint();
  // 同步提示同理：0.9.7 起同步也走"当前可见条件"，提示必须跟着筛选变。
  updateSyncHint();
  $("#count-related").textContent = number(visible.length);
  const totalPages = Math.max(1, Math.ceil(visible.length / state.pageSize));
  if (state.page > totalPages) state.page = totalPages;
  if (state.page < 1) state.page = 1;
  const start = (state.page - 1) * state.pageSize;
  const pageRows = visible.slice(start, start + state.pageSize);
  $("#related").innerHTML = relatedTable(pageRows);
  // 当前页按需补查含质押总余额（未缓存的地址）；不阻塞表格渲染。
  loadVisibleBalanceTotals(pageRows);
  renderRelatedPagination(visible.length, totalPages);
  renderAmountFilterHint(baseRows.length, visible.length);
  renderStrengthFilterHint(visible.length);
  const removedNote = $("#removed-note");
  if (removedNote) {
    const notes = [];
    if (state.removedAddresses.size) {
      notes.push(`已手动移除 ${state.removedAddresses.size} 个关联地址（点「刷新结果」按本地数据剔除它们和只经由它们连通的下游，不调用 API）`);
    }
    if (state.exchangePruned.size) {
      notes.push(`已按「标为交易所」隐藏 ${state.exchangePruned.size} 个只经由交易所连通的地址（刷新后由后端确认）`);
    }
    if (state.filteredOut.size) {
      notes.push(`已按过滤条件隐藏 ${state.filteredOut.size} 个交易所/验证者/公共地址（取消勾选即可恢复；要连下游一起消失请重新扫描）`);
    }
    if (notes.length) {
      removedNote.textContent = notes.join("；");
      removedNote.classList.remove("hidden");
    } else {
      removedNote.classList.add("hidden");
      removedNote.textContent = "";
    }
  }
  updateRefreshButton();
}

function renderRelatedPagination(total, totalPages) {
  const box = $("#related-pagination");
  if (!box) return;
  if (!total) {
    box.innerHTML = "";
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const start = (state.page - 1) * state.pageSize + 1;
  const end = Math.min(total, state.page * state.pageSize);
  const sizeOptions = PAGE_SIZES.map((size) =>
    `<option value="${size}"${size === state.pageSize ? " selected" : ""}>${size}</option>`
  ).join("");
  box.innerHTML = `<div class="pagination">
    <div class="pagination-range">第 ${number(start)}–${number(end)} 条，共 ${number(total)} 条</div>
    <label class="pagination-size">每页<select id="related-page-size" aria-label="每页显示条数">${sizeOptions}</select>条</label>
    <div class="pagination-nav">
      <button class="ghost" type="button" data-page-jump="first"${state.page === 1 ? " disabled" : ""}>首页</button>
      <button class="ghost" type="button" data-page-jump="prev"${state.page === 1 ? " disabled" : ""}>上一页</button>
      <span class="pagination-input">第<input id="related-page-input" type="number" min="1" max="${totalPages}" value="${state.page}" aria-label="跳转到第几页">/ ${number(totalPages)} 页</span>
      <button class="ghost" type="button" data-page-jump="next"${state.page === totalPages ? " disabled" : ""}>下一页</button>
      <button class="ghost" type="button" data-page-jump="last"${state.page === totalPages ? " disabled" : ""}>末页</button>
    </div>
  </div>`;
}

function gotoRelatedPage(target) {
  const totalPages = Math.max(1, Math.ceil(relatedVisibleRows().length / state.pageSize));
  let page = target;
  if (target === "first") page = 1;
  else if (target === "last") page = totalPages;
  else if (target === "prev") page = state.page - 1;
  else if (target === "next") page = state.page + 1;
  page = Number(page);
  if (!Number.isFinite(page)) return;
  page = Math.min(totalPages, Math.max(1, Math.trunc(page)));
  if (page === state.page) return;
  state.page = page;
  refreshRelatedTable();
  const panel = $("#related");
  if (panel) panel.scrollIntoView({ block: "nearest" });
}

function setRelatedPageSize(value) {
  const size = Number(value);
  if (!PAGE_SIZES.includes(size)) return;
  state.pageSize = size;
  state.page = 1;
  try {
    window.localStorage.setItem("wb.relatedPageSize", String(size));
  } catch (error) {
    /* 隐私模式下 localStorage 可能不可用，忽略即可。 */
  }
  refreshRelatedTable();
}

function updateRefreshButton() {
  const button = $("#refresh-result");
  if (!button) return;
  const count = state.removedAddresses.size;
  const label = $("#refresh-result-label");
  const text = count ? `刷新结果（已移除 ${count}）` : "刷新结果";
  if (label) label.textContent = text;
  else button.textContent = text;
  button.disabled = !state.lastResult;
  /* 有手动移除时按钮保持高亮呼吸，提示"这里点了才会真的重查"。 */
  button.classList.toggle("is-armed", count > 0);
  button.title = count
    ? `已手动移除 ${count} 个关联地址，点这里按本地数据重算（不调用 API）：剔掉它们以及只经由它们连通的线索`
    : "按本地数据重算（不调用 API）：剔掉已移除的地址及其下游；要看最新链上数据请点「扫描关联」";
}

async function removeRelation(address) {
  /* 点「移除关联」= 永久标记为干扰地址（写进数据库，全机共享）。

     以前只是往 state.removedAddresses 里塞一条，只活在浏览器内存：刷新页面
     就没了，而且自动入库把地址加回库之后，下次重开页面它又完整出现。
     现在改成落库——0.9.5 的行为：
       · 任何一次扫描都不再显示它，也连带剪掉经由它的下游；
       · 不进地址库、不需要选分类（用户要的正是"不方便分类但确定是干扰"）；
       · 不阻止自动入库（地址进不进库由金额阈值决定，与显示无关）；
       · 主机 / 手机 / 远程电脑一致，重启服务也在。 */
  const seed = state.lastResult?.seed || state.seed || "";
  try {
    const data = await api("/api/relations/removed", {
      method: "POST",
      body: JSON.stringify({ address, seed }),
    });
    // 本地也记一份：立刻从当前表格里去掉，不等重新查询。
    state.removedAddresses.add(address);
    applyRemovedLocally(address);
    refreshRelatedTable();
    updateRemovedBar(data.total);
    toast(
      data.created
        ? `已标记为干扰地址，以后扫描都不再显示它和它的下游（共 ${data.total} 个）。可在下方「已移除」里恢复。`
        : `这个地址已经在干扰名单里（共 ${data.total} 个），本次是重复标记。`,
      false,
    );
  } catch (error) {
    toast(error.message, true);
  }
}

/* 从当前结果里就地剔除：被移除地址本身 + 与它有过直接转账往来的地址（下游）。
   后端重查时也是这套规则（relation.py 的 pruned_contacts），这里保持一致，
   避免"点了没反应、要等刷新"的错觉。 */
function applyRemovedLocally(address) {
  const result = state.lastResult;
  if (!result) return;
  const contacts = new Set([address]);
  for (const edge of result.edges || []) {
    const from = edge.from || edge.from_address;
    const to = edge.to || edge.to_address;
    if (from === address && to) contacts.add(to);
    else if (to === address && from) contacts.add(from);
  }
  state.removedContacts = contacts;
  if (Array.isArray(result.related)) {
    result.related = result.related.filter((row) => !contacts.has(row.address));
  }
}

function updateRemovedBar(total) {
  const bar = $("#removed-bar");
  if (!bar) return;
  const count = Number(total ?? state.removedAddresses.size);
  bar.classList.toggle("hidden", !count);
  const label = $("#removed-count");
  if (label) label.textContent = String(count);
}

/* 拉取「已移除（干扰地址）」清单。全机共享，所以别处标的这里也能看到。 */
async function loadRemovedRelations() {
  try {
    const data = await api("/api/relations/removed");
    state.removedList = Array.isArray(data.items) ? data.items : [];
    updateRemovedBar(data.total ?? state.removedList.length);
    renderRemovedList();
  } catch {
    state.removedList = [];
  }
}

function renderRemovedList() {
  const list = $("#removed-list");
  if (!list) return;
  const items = state.removedList || [];
  if (!items.length) {
    list.innerHTML = '<div class="placeholder">还没有标记任何干扰地址。在关联结果里点「移除关联」就会出现在这里。</div>';
    return;
  }
  list.innerHTML = items
    .map(
      (item) => `<div class="removed-item">
        <div class="removed-main">
          <code title="${esc(item.address)}">${esc(shortAddr(item.address))}</code>
          ${item.note ? `<small>${esc(item.note)}</small>` : ""}
          ${item.seed ? `<small class="removed-seed">来自 ${esc(shortAddr(item.seed))} 的扫描</small>` : ""}
        </div>
        <button class="ghost removed-restore" data-restore-removed="${esc(item.address)}" type="button">恢复</button>
      </div>`,
    )
    .join("");
}

async function restoreRemoved(address) {
  try {
    const data = await api(`/api/relations/removed/${encodeURIComponent(address)}`, {
      method: "DELETE",
    });
    // 恢复后重新查一次结果，让它（和它的下游）回到表里。
    state.removedAddresses.delete(address);
    state.removedContacts = null;
    await loadRemovedRelations();
    toast(
      data.removed
        ? `已恢复，下次刷新结果时会重新出现（还剩 ${data.total} 个干扰地址）。`
        : "这个地址本来就不在干扰名单里。",
      false,
    );
    if (state.lastResult) recomputeLocally();
  } catch (error) {
    toast(error.message, true);
  }
}

async function clearRemovedRelations() {
  const count = (state.removedList || []).length || state.removedAddresses.size;
  if (!count) return;
  if (!window.confirm(`确定要清空全部 ${count} 个干扰标记吗？清空后这些地址会重新出现在扫描结果里。`)) return;
  try {
    const data = await api("/api/relations/removed/clear", { method: "POST" });
    state.removedAddresses.clear();
    state.removedContacts = null;
    await loadRemovedRelations();
    toast(`已清空 ${data.cleared} 个干扰标记。`, false);
    if (state.lastResult) recomputeLocally();
  } catch (error) {
    toast(error.message, true);
  }
}

/* 0 个关联地址时，必须告诉用户"为什么是空表"，否则很容易被当成工具坏了。
   最常见的两种：Taostats API key 没配（只回退了本地索引）、过滤/阈值把结果挡光。

   0.8.16 修正：以前只要「taostats 数据源 + 0 次请求 + LOCAL_FALLBACK」就断定
   「没有可用的 API key」。但网络够不到 taostats.io（代理没开、被墙）时结果完全
   一样——于是查询因为网络失败，页面却叫人去填 key，方向全错。现在优先看服务端
   给的 api_error_kind，只有真的没有 key 才那么说。 */
function emptyResultReason(data) {
  if ((data.related || []).length) return null;
  const warnings = [...(data.warnings || []), ...(data.limitations || [])].join(" ");
  const errorKind = data.api_error_kind || "";
  const apiError = data.api_error || "";
  // key 缺失只有一种确凿证据：服务端明确说没配。不再靠"0 次请求"反推。
  const keyMissing = /未配置.*API key|没有可用的.*API key/i.test(warnings)
    || errorKind === "auth" && /API key/i.test(apiError) && /未配置/i.test(apiError);
  const networkFailed = errorKind === "network" || (!keyMissing && Boolean(apiError));
  const points = [];
  if (keyMissing) {
    points.push("当前服务没有可用的 Taostats API key，这次查询只读了本地索引。");
  } else if (networkFailed) {
    points.push(`连不上 Taostats 接口（不是 API key 的问题）：${apiError || "请求失败"}。`);
  }
  if (data.freshness === "LOCAL_FALLBACK") {
    points.push(`本地索引里没有这个地址的转账记录（本地共 ${number(data.local_transfer_count || 0)} 条转账，覆盖区间有限）。`);
  } else if (data.data_source === "local" && data.freshness === "EMPTY_INDEX") {
    points.push("本地索引是空的：先在「更新链上索引」里扫描最新区块，或勾选「使用 Taostats 历史索引」再查。");
  }
  if (networkFailed) {
    points.push("检查本机代理软件（Clash 等）是否在运行、系统代理是否已开启，然后重新查询；点「更新日志 → 环境自检」可以看到「出站网络」每一项的实际结果。");
  } else if (keyMissing || data.freshness === "LOCAL_FALLBACK") {
    points.push("保存 API key（或取消勾选「使用 Taostats 历史索引」只查本地）后重新查询。");
  } else if (data.data_source === "taostats" && !(data.taostats_transfer_count > 0)) {
    points.push("Taostats 返回 0 条转账：这个地址在该数据源里没有可用的转账历史。");
  }
  const filtered = (data.exchange_addresses_filtered || 0) + (data.validator_addresses_filtered || 0);
  if (filtered > 0) {
    points.push(`过滤条件排除了 ${number(filtered)} 个地址（交易所/验证者），可以取消过滤再看一次。`);
  }
  const policy = data.policy || {};
  const directFloor = Number(policy.min_direct_tao || 0);
  if (directFloor > 0 || Number(policy.min_edge_tao) > 0 || Number(policy.min_total_tao) > 0) {
    const directText = directFloor > 0
      ? `≥ ${policy.min_direct_tao} TAO`
      : "不限金额（0）";
    points.push(`当前金额门槛：1 级直连 ${directText}、第 2 跳及更深单笔 ≥ ${policy.min_edge_tao} TAO、每个关联地址累计 ≥ ${policy.min_total_tao} TAO；不达标的转账不会建立关联。`);
  }
  if (data.pagination_complete === false) {
    points.push("历史分页没有读完整（额度或服务端窗口限制），可以稍后重查或调高查询轮数。");
  }
  if (!points.length) {
    points.push("数据源里没有符合当前层级/方向/金额条件的转账记录。");
  }
  return { keyMissing, networkFailed, points };
}

function emptyResultSummary(data) {
  const reason = emptyResultReason(data);
  if (!reason) return "";
  if (reason.keyMissing) return "未配置 Taostats API key，只查了本地索引";
  if (reason.networkFailed) return "连不上 Taostats 接口，只查了本地索引";
  return "数据源里没有符合条件的转账";
}

function focusTaostatsKey(message) {
  toast(message, true);
  // key 现在是池化管理，没有单个输入框可聚焦：展开面板并滚到"添加 key"那一行。
  setApiKeyBody(true);
  const input = $("#keypool-new-key");
  if (!input) return;
  input.scrollIntoView({ behavior: "smooth", block: "center" });
  input.focus();
}

function renderResultAlert(data) {
  const box = $("#result-alert");
  if (!box) return;
  const reason = emptyResultReason(data);
  if (!reason) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = `<div class="alert-title">本次查询没有得到关联地址</div><ul>${reason.points.map((text) => `<li>${esc(text)}</li>`).join("")}</ul>${reason.keyMissing ? '<div class="alert-actions"><button class="secondary" type="button" data-alert-action="key">去填写 Taostats API key</button></div>' : ""}`;
  const action = box.querySelector("[data-alert-action='key']");
  if (action) {
    action.addEventListener("click", () => {
      focusTaostatsKey("粘贴 Taostats API key 后点「保存 API key」，再重新查询。");
    });
  }
}

function renderResult(data) {
  state.lastResult = data;
  // 新扫描结果：余额缓存失效（新结果可能含新地址），重新按需查当前页。
  state.balanceTotalCache = {};
  $("#empty").classList.add("hidden");
  $("#result").classList.remove("hidden");
  renderResultAlert(data);
  const sourcesLabel = (data.data_sources_used || []).map(sourceLabel).join(" + ") || "无数据来源";
  // 画像请求（最多 2 次）单独标出来：它跑在扫描之前，用户容易以为白花了额度。
  const profileRequests = Number(data.seed_profile_requests) || 0;
  const profileUsage = profileRequests > 0 ? ` + 起始地址画像 ${profileRequests} 次` : "";
  const apiUsage = data.data_source === "taostats"
    ? ` · API 请求 ${data.api_requests}/${data.api_request_budget ?? "?"} 次（优先一级关联转账）${profileUsage} · 返回转账 ${data.taostats_transfer_count} 条 · 缓存命中 ${data.api_cache_hits} 次`
    : (profileRequests > 0 ? ` · 起始地址画像 ${profileRequests} 次` : "");
  const stakeUsage = data.stake_transfer_count > 0 ? ` · 子网 stake 转移 ${data.stake_transfer_count} 条` : "";
  $("#result-subtitle").textContent = `${shortAddr(data.seed)} · 最多 ${data.max_depth} 级 · 来源 ${sourcesLabel}${apiUsage}${stakeUsage} · 数据截止 ${data.data_cutoff_block ? number(data.data_cutoff_block) : "未采集"} 区块`;
  setSeedAddress(data.seed);
  $("#side-seed").classList.remove("hidden");
  const resultProfile = data.seed_profile || {};
  if (hasSeedProfileValues(resultProfile)) {
    rememberSeedProfile(data.seed, resultProfile, data.seed_balance_tao, data.seed_profile_requests);
    renderSeedProfile(resultProfile, data.seed_balance_tao);
  } else if (!restoreSeedProfile(data.seed)) {
    renderSeedProfile({}, data.seed_balance_tao);
  }
  const paginationBadge = data.data_source === "taostats" && data.pagination_complete === false
    ? '<span class="badge warn">分页未完整</span>' : "";
  const windowBadge = data.provider_window_truncated
    ? '<span class="badge warn">服务端历史窗口有限</span>' : "";
  $("#result-badges").innerHTML = `<span class="badge ${data.freshness === "LOCAL_INDEX" || data.freshness === "TAOSTATS_INDEX" ? "" : "warn"}">${esc(freshnessLabel(data.freshness, data))}</span><span class="badge">${esc(coverageLabel(data.coverage))}</span>${paginationBadge}${windowBadge}${data.seed_is_in_library ? '<span class="badge warn">起始地址已命中地址库</span>' : ""}`;
  // 层级筛选沿用上次选择；但如果上次选的是 5 级、这次只扫了 3 级，
  // 保留「只看 5 级」会让表格空白，看起来像查询失败，所以这时回到全部。
  const resultDepth = Number(data.max_depth) || state.defaultDepth;
  if (state.depthFilter !== "all" && Number(state.depthFilter) > resultDepth) {
    state.depthFilter = "all";
  }
  $("#related-depth-filter").value = state.depthFilter;
  // 新结果到达时，强度筛选控件也要反映 state（例如上一轮设过"强及以上"）。
  const strengthSelect = $("#related-strength-filter");
  if (strengthSelect) strengthSelect.value = state.strengthFilter;
  syncAmountFilterControls();
  $("#cutoff").textContent = data.data_cutoff_block ? number(data.data_cutoff_block) : "-";
  const seedHit = $("#seed-library-hit");
  const seedMatches = data.seed_library_matches || [];
  if (seedMatches.length) {
    seedHit.classList.remove("hidden");
    $("#seed-library-hit-content").innerHTML = `<div class="library-hit-list">${seedMatches.map((entry) => `<div class="library-hit-item"><b>${esc(libraryName(entry.label, entry.category))}</b><span> · ${esc(entry.category)}${entry.note ? ` · ${esc(entry.note)}` : ""}</span></div>`).join("")}</div>`;
  } else {
    seedHit.classList.add("hidden");
    $("#seed-library-hit-content").textContent = "";
  }
  refreshRelatedTable();
  const libraryHitCount = (data.library_matches || []).length;
  $("#sync-matched").disabled = libraryHitCount === 0;
  // 同步目标默认跟随「命中的标签组」；地址库还没加载时先拉一次再定默认值。
  if (state.library.length) {
    fillSyncGroupSelect();
    applyDefaultSyncGroup();
  } else {
    loadLibrary()
      .then(() => { fillSyncGroupSelect(); applyDefaultSyncGroup(true); })
      .catch(() => {});
  }
  updateBookHint();
  $("#warnings").innerHTML = [...data.warnings, ...data.limitations].map((text) => `<li>${esc(text)}</li>`).join("");
  document.querySelectorAll("[data-use-address]").forEach((button) => button.addEventListener("click", () => {
    $("#seed").value = button.dataset.useAddress;
    if (window.revealSeedTail) window.revealSeedTail($("#seed"));
    window.scrollTo({ top: 0, behavior: "smooth" });
  }));
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let activeJob = null;
let jobStopping = false;

const JOB_KIND_LABELS = {
  transfer_shallow: "一级关联转账",
  stake_shallow: "一级子网转移",
  transfer_deep: "二级及更深转账",
  transfer_pages: "转账历史翻页",
  stake_deep: "二级及更深子网转移",
};

function describeRound(counts, labels) {
  const dict = labels || JOB_KIND_LABELS;
  const parts = Object.entries(counts || {})
    .filter(([, count]) => count > 0)
    .map(([key, count]) => `${dict[key] || key} ${count} 个`);
  return parts.join("、");
}

function showJobProgress(state) {
  /* 动态进度框。三种来源共用一套渲染：
       - 点「扫描关联」后的本地占位（local_placeholder，立刻出现）
       - 排队的工单（status === "queued"，显示排第几、大概等多久）
       - 真正在跑的工单（running/waiting/finalizing，显示轮次和请求数）
     用户明确要求「生成工单等待查询的过程仍然需要有进度反馈，防止卡死还不知
     道」，所以排队态也要有内容，不能只写"排队中"。 */
  const box = $("#job-progress");
  const text = $("#job-text");
  const planLine = $("#job-plan");
  const cancel = $("#cancel-job");
  if (!state) {
    box.classList.add("hidden");
    if (planLine) planLine.textContent = "";
    jobStopping = false;
    if (cancel) {
      cancel.disabled = false;
      cancel.textContent = "停止续查";
      cancel.classList.add("hidden");
    }
    return;
  }
  box.classList.remove("hidden");

  const parts = [];
  const placeholder = Boolean(state.local_placeholder);
  if (placeholder) {
    // 刚点下去、还没拿到作业 id：只报当前在做什么，不要假装有进度。
    parts.push(state.stage_text || "正在准备查询…");
  } else if (state.status === "queued") {
    const position = Number(state.queue_position) || 0;
    parts.push(position > 0 ? `排队中：你排第 ${position} 位` : "排队中：马上开始");
    const wait = Number(state.queue_wait_seconds) || 0;
    if (wait > 0) parts.push(`预计约 ${formatDuration(wait)}后开始`);
    if (state.owner) parts.push(`发起人 ${state.owner}`);
  } else if (state.status === "running") {
    parts.push(`正在执行第 ${state.rounds_done + 1}/${state.max_rounds} 轮`);
  } else if (state.status === "waiting") {
    parts.push(`已完成第 ${state.rounds_done}/${state.max_rounds} 轮`);
  } else if (state.status === "finalizing") {
    parts.push("查询已结束，正在合成结果（最多约 12 秒）");
  } else if (state.status === "starting") {
    parts.push(state.stage_text || "正在准备查询…");
  }

  if (!placeholder) {
    parts.push(`累计请求 ${state.requests_total} 次`);
    if (state.prefetched_requests > 0) {
      parts.push(`起始地址画像已用 ${state.prefetched_requests} 次`);
    }
    if (state.remaining_requests > 0) {
      parts.push(`剩余 ${state.remaining_requests} 个请求（约 ${state.estimated_rounds_left} 轮）`);
    } else if (state.status !== "queued") {
      parts.push("待查队列已清空");
    }
    parts.push(`已发现 ${state.queued_addresses} 个地址`);
    if (state.status === "waiting" && state.next_round_in > 0) {
      parts.push(`下一轮约 ${state.next_round_in} 秒后`);
    }
    if (state.error) parts.push(state.error);
    if (state.cancel_requested) {
      parts.push("已收到停止指令：当前请求一结束立即出结果（最长约 20 秒）");
    }
  }
  if (text) text.textContent = parts.join(" · ");

  const lines = [];
  if (placeholder) {
    lines.push("正在读取起始地址画像，随后会把查询工单排进队列");
  } else if (state.status === "queued") {
    lines.push("同一时刻只跑一个工单，前面收尾后自动开始，不用重新点击");
  }
  const last = state.last_round;
  if (last && last.requests > 0) {
    lines.push(`上一轮实际查询：${describeRound(last.counts, state.kind_labels) || "无"}（${last.requests} 次请求，新增 ${last.new_addresses} 个地址 / ${last.new_records} 条记录）`);
  }
  const plan = state.next_round_plan;
  if (plan && plan.requests > 0) {
    lines.push(`下一轮计划查询：${describeRound(plan.counts, state.kind_labels) || "无"}（${plan.requests} 次请求）`);
  }
  if (planLine) planLine.textContent = lines.join("　|　");

  // 停止按钮只在「真的有一个在跑的作业」时给。排队中点了没意义（还没跑），
  // 占位阶段更是没 id 可发。
  if (cancel) {
    const canCancel = !placeholder && Boolean(activeJob) && state.status !== "queued";
    cancel.classList.toggle("hidden", !canCancel);
  }
}

/* 秒数 → 人话。用于排队估算，别让用户看到「约 3720 秒」。 */
function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total} 秒`;
  if (total < 3600) {
    const minutes = Math.floor(total / 60);
    const rest = total % 60;
    return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分钟`;
  }
  const hours = Math.floor(total / 3600);
  const rest = Math.round((total % 3600) / 60);
  return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
}

async function cancelActiveJob() {
  if (!activeJob || jobStopping) return;
  jobStopping = true;
  const button = $("#cancel-job");
  button.disabled = true;
  button.textContent = "正在停止…";
  $("#job-text").textContent = "正在停止：当前请求结束后立即出结果，请稍候…";
  // 停止请求会在后台合成部分结果，可能比轮询慢；这里不阻塞轮询。
  api(`/api/relations/jobs/${activeJob}/cancel`, { method: "POST" }).catch((error) => {
    jobStopping = false;
    button.disabled = false;
    button.textContent = "停止续查";
    toast(error.message, true);
  });
}

async function runRelationJob(payload) {
  const created = await api("/api/relations/jobs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const jobId = created.job_id;
  activeJob = jobId;
  showJobProgress(created);
  let last = created;
  while (activeJob === jobId) {
    if (last.status === "complete") {
      activeJob = null;
      showJobProgress(null);
      renderResult(last.result);
      const libraryHitCount = (last.result.library_matches?.length || 0) + (last.result.seed_library_matches?.length || 0);
      const relatedCount = last.result.related.length;
      if (!relatedCount) {
        toast(`分轮查询完成（${last.rounds_done} 轮、${last.requests_total} 次请求），但没有关联地址：${emptyResultSummary(last.result)}。`, true);
      } else {
        toast(`分轮查询完成：共 ${last.rounds_done} 轮、${last.requests_total} 次请求，${relatedCount} 个关联地址，${libraryHitCount} 个地址库命中。`);
      }
      return;
    }
    if (last.status === "cancelled") {
      activeJob = null;
      showJobProgress(null);
      if (last.result) {
        renderResult(last.result);
        const remaining = last.remaining_requests || 0;
        const summary = `已停止续查：完成 ${last.rounds_done} 轮、${last.requests_total} 次请求，当前得到 ${last.result.related.length} 个关联地址`;
        toast(
          remaining > 0
            ? `${summary}；仍有 ${last.pending_transfer} 个转账明细 / ${last.pending_stake} 个子网请求（共 ${remaining} 个）未查询。`
            : `${summary}；停止时待查队列已清空。`,
          remaining > 0 || !last.result.related.length
        );
      } else {
        toast("已停止续查。", true);
      }
      return;
    }
    if (last.status === "failed") {
      activeJob = null;
      showJobProgress(null);
      toast(last.error || "分轮查询失败。", true);
      return;
    }
    // 轮询间隔按状态给：
    //   finalizing / 正在停止 → 800ms（马上就出结果了）
    //   queued（排队中）      → 3000ms（排多久都可能，别太密）
    //   其他                  → 3000ms
    await sleep(jobStopping || last.status === "finalizing" ? 800 : 3000);
    if (activeJob !== jobId) return;
    try {
      last = await api(`/api/relations/jobs/${jobId}`);
      // 每次轮询都把最新进度画出来：排队位置、轮次、请求数都会变。
      // 以前只在创建时画一次，中间过程用户看不到，像是"卡住了"。
      showJobProgress(last);
    } catch (error) {
      activeJob = null;
      showJobProgress(null);
      throw error;
    }
  }
}

function scanPayload(seed) {
  const direction = $("#direction").value;
  // 层级下拉由 /api/overview 返回后才填充；如果用户在返回前就点了扫描，
  // value 会是空串，Number("") = 0 会被后端 ge=1 拒掉。这里兜底成默认层级。
  const depth = Number($("#depth").value) || state.defaultDepth;
  return {
    seed,
    depth,
    min_edge_tao: $("#min-edge").value,
    min_total_tao: $("#min-total").value,
    // 1 级关联直连门槛：0 = 不限（旧行为），>0 才挡住小额蹭关联。
    min_direct_tao: $("#min-direct")?.value ?? "0",
    include_incoming: direction !== "outgoing",
    include_outgoing: direction !== "incoming",
    data_source: $("#taostats-source").checked ? "taostats" : "local",
    filter_exchanges: $("#filter-exchanges").checked,
    filter_validators: $("#filter-validators").checked,
    filter_systems: $("#filter-systems").checked,
    filter_publics: $("#filter-publics") ? $("#filter-publics").checked : false,
  };
}

/* -- 起始地址记忆 ----------------------------------------------------------
   用户天天查的还是那几个地址，每次打开都要重新粘贴很烦。记在浏览器本地
   （localStorage），只存地址本身、不上传，多设备各自独立。

   故意不记"用户正在输入的草稿"：只在真正发起查询时写入，否则一个打错的
   半截地址也会被留下，下次打开还占着输入框。 */
const SEED_STORAGE_KEY = "wallet-link-last-seed";

function rememberSeed(seed) {
  const value = String(seed || "").trim();
  if (!value) return;
  try {
    localStorage.setItem(SEED_STORAGE_KEY, value);
  } catch (error) {
    // 隐私模式 / 存储被禁用时静默跳过：记忆是便利功能，不该影响查询。
  }
}

function restoreSeed() {
  const input = $("#seed");
  if (!input || input.value.trim()) return;
  let saved = "";
  try {
    saved = localStorage.getItem(SEED_STORAGE_KEY) || "";
  } catch (error) {
    return;
  }
  saved = saved.trim();
  if (saved) input.value = saved;
}

async function runRelations(keepRemovals = false) {
  const seed = $("#seed").value.trim();
  if (!seed) { toast("请先输入起始地址。", true); return; }
  if ($("#taostats-source").checked && state.taostatsConfigured === false) {
    focusTaostatsKey("还没保存 Taostats API key：先粘贴 key 并点「保存 API key」；或取消勾选「使用 Taostats 历史索引」只查本地索引。");
    return;
  }
  // 记下这次查的起始地址：刷新页面 / 关掉浏览器再打开，输入框还在原处。
  rememberSeed(seed);
  const button = $("#run-scan");
  button.disabled = true;
  button.textContent = "扫描中…";
  // **立刻**把动态框显示出来。
  //
  // 以前这里要等 `prefetchSeedProfile` 跑完（2 次 Taostats 请求，慢的时候
  // 十几秒甚至更久）才创建作业，动态框要等作业创建后才出现——用户点了按钮
  // 之后长时间看到的是"什么都没发生"，正是他说的"延迟很久才出现"。
  // 现在先放一个本地占位状态，让进度框马上出来，再把真实进度覆盖上去。
  showJobProgress({
    status: "starting",
    seed,
    rounds_done: 0,
    requests_total: 0,
    remaining_requests: 0,
    pending_transfer: 0,
    pending_stake: 0,
    queued_addresses: 0,
    local_placeholder: true,
    stage_text: "正在读取起始地址画像…",
  });
  if (!keepRemovals) {
    state.removedAddresses.clear();
    state.exchangePruned.clear();
    // 新一轮结果自带服务端过滤，本地的"已隐藏"记录不再适用。
    state.filteredOut.clear();
    state.page = 1;
  }
  try {
    const requestedSource = $("#taostats-source").checked ? "taostats" : "local";
    const payload = scanPayload(seed);
    if (state.removedAddresses.size) {
      payload.removed_addresses = [...state.removedAddresses];
    }
    // 起始地址画像与扫描任务并行：画像只负责填充左栏，不能再阻塞任务入队。
    // Taostats 网络异常时，画像请求可能重试很久；若串行等待，用户会一直
    // 停在“正在读取起始地址画像”，连队列状态都看不到。
    prefetchSeedProfile(seed, requestedSource);
    payload.prefetched_requests = 0;
    if (requestedSource === "taostats" && $("#multi-round").checked) {
      const rounds = Math.min(100, Math.max(1, Number($("#max-rounds").value) || 5));
      $("#max-rounds").value = rounds;
      payload.max_rounds = rounds;
      button.textContent = "分轮查询中…";
      await runRelationJob(payload);
      return;
    }
    // 单轮查询（不分轮）：占位框已经在点了按钮的瞬间显示出来，这里把文案
    // 推进到"正在查询"，让用户知道画像查完了、正在跑关联。
    showJobProgress({
      status: "starting",
      seed,
      rounds_done: 0,
      requests_total: payload.prefetched_requests || 0,
      prefetched_requests: payload.prefetched_requests || 0,
      remaining_requests: 0,
      pending_transfer: 0,
      pending_stake: 0,
      queued_addresses: 0,
      local_placeholder: true,
      stage_text: "正在查询关联地址（单轮模式，通常几十秒内出结果；画像同时加载）…",
    });
    const data = await api("/api/relations", { method: "POST", body: JSON.stringify(payload) });
    if (requestedSource === "taostats" && data.data_source !== "taostats") {
      toast("当前后台尚未加载 Taostats 接入版本。请在项目 PowerShell 窗口执行 .\\stop.ps1，再执行 .\\start.ps1。", true);
      return;
    }
    renderResult(data);
    const libraryHitCount = data.library_matches.length + (data.seed_library_matches || []).length;
    if (!data.related.length) {
      toast(`查询完成，但没有关联地址：${emptyResultSummary(data)}。原因见结果区顶部提示。`, true);
    } else {
      toast(`查询完成：${data.related.length} 个关联地址，${libraryHitCount} 个地址库命中。${data.pagination_complete === false ? "部分历史尚未读取完，请查看提示。" : ""}`, data.pagination_complete === false);
    }
  } catch (error) {
    if (/API key|Taostats/i.test(error.message || "")) {
      focusTaostatsKey(error.message);
    } else {
      toast(error.message, true);
    }
  } finally {
    activeJob = null;
    showJobProgress(null);
    button.disabled = false;
    button.textContent = "扫描关联";
  }
}

/* 批量补录：0.3.0 之前的结果没有落库，只能按地址重跑一遍再归档。
   地址之间留出间隔，避免 Taostats 每分钟 5 次的上限被连续打满。 */
const backfill = { running: false, stop: false };

function parseBackfillSeeds(text) {
  const seen = new Set();
  const seeds = [];
  (text || "").split(/[\s,;，；、]+/).forEach((raw) => {
    const value = raw.trim();
    if (!value || seen.has(value)) return;
    if (!/^[1-9A-HJ-NP-Za-km-z]{47,48}$/.test(value)) return;
    seen.add(value);
    seeds.push(value);
  });
  return seeds;
}

function renderBackfillProgress(text, error = false) {
  const box = $("#backfill-progress");
  if (!text) { box.classList.add("hidden"); box.textContent = ""; return; }
  box.classList.remove("hidden");
  box.classList.toggle("is-error", error);
  box.textContent = text;
}

async function runBackfill() {
  if (backfill.running) return;
  const seeds = parseBackfillSeeds($("#backfill-seeds").value);
  if (!seeds.length) {
    toast("请先粘贴至少一个有效起始地址（每行一个，48 位 SS58 地址）。", true);
    return;
  }
  const payloadBase = scanPayload("");
  const interval = payloadBase.data_source === "taostats" ? 12000 : 2500;
  backfill.running = true;
  backfill.stop = false;
  $("#start-backfill").disabled = true;
  $("#stop-backfill").disabled = false;
  let ok = 0;
  let failed = 0;
  let related = 0;
  const failures = [];
  try {
    for (let index = 0; index < seeds.length; index += 1) {
      if (backfill.stop) break;
      const seed = seeds[index];
      renderBackfillProgress(
        `正在补录 ${index + 1}/${seeds.length}：${seed.slice(0, 8)}… · 成功 ${ok} / 失败 ${failed}`
      );
      try {
        // 补录不走左栏预取（一次几十个地址，逐个预取只会多花额度），
        // 画像交给 result 合成阶段一次性取，这里传 0。
        const data = await api("/api/relations", {
          method: "POST",
          body: JSON.stringify({ ...payloadBase, seed, prefetched_requests: 0 }),
        });
        ok += 1;
        related += data.related.length;
      } catch (error) {
        failed += 1;
        failures.push(`${seed.slice(0, 8)}… ${error.message}`);
      }
      renderBackfillProgress(
        `已完成 ${index + 1}/${seeds.length} · 成功 ${ok} / 失败 ${failed} · 累计 ${related} 个关联地址`
      );
      if (index < seeds.length - 1 && !backfill.stop) await sleep(interval);
    }
    await loadHistory(0);
    const stopped = backfill.stop && ok + failed < seeds.length;
    const summary = `${stopped ? "已停止补录" : "补录完成"}：成功 ${ok} 个、失败 ${failed} 个，累计 ${related} 个关联地址，结果已写入查询记录。`;
    renderBackfillProgress(failures.length ? `${summary}\n失败明细：${failures.slice(0, 5).join("；")}` : summary, failed > 0);
    toast(summary, failed > 0 && !ok);
  } finally {
    backfill.running = false;
    $("#start-backfill").disabled = false;
    $("#stop-backfill").disabled = true;
  }
}

async function scanBlocks(advance) {
  const buttons = [$("#scan-latest"), $("#scan-advance")];
  const labels = buttons.map((button) => (button ? button.textContent : ""));
  buttons.forEach((button) => { button.disabled = true; });
  // 首次扫描要先拉链上 runtime 元数据（实测 25~130 秒），期间界面没有任何
  // 变化会让人以为卡死/失败，这里明确告诉用户在等什么。
  const active = advance ? $("#scan-advance") : $("#scan-latest");
  if (active) {
    active.textContent = "扫描中（首次预热约 1 分钟）…";
    active.title = "正在连接节点并拉取 runtime 元数据，首次扫描较慢，之后会快很多";
  }
  try {
    const result = await api(`/api/scan?blocks=${encodeURIComponent($("#scan-blocks").value)}&advance=${advance}`, { method: "POST" });
    const warm = result.warmup_seconds ? `（运行时预热 ${Math.round(result.warmup_seconds)} 秒）` : "";
    toast(`扫描完成：${result.scanned_blocks} 块，新增 ${result.transfer_count} 条转账${warm}。`);
    await loadOverview();
  } catch (error) {
    toast(`扫描失败：${error.message}`, true);
    await loadOverview();
  } finally {
    buttons.forEach((button, index) => {
      if (!button) return;
      button.disabled = false;
      button.textContent = labels[index];
      button.removeAttribute("title");
    });
  }
}

function taostatsAccountUrl(address) {
  return `https://taostats.io/account/${encodeURIComponent(address)}`;
}

function addressLink(address, text) {
  return `<a class="addr-link" href="${esc(taostatsAccountUrl(address))}" target="_blank" rel="noopener" title="在 Taostats 查看该地址详情（余额、质押、交易）">${esc(text || address)}</a>`;
}

function libraryRowsTable(rows) {
  const rowsHtml = rows.map((row) => {
    // 官方名单同步来的交易所：判定固定，不给「改为否定 / 重置」入口。
    const exchangeControl = !isLibraryExchangeRow(row)
      ? ""
      : row.exchange_locked
        ? `<div class="exchange-confirm-control"><span class="tag" title="${row.builtin_locked ? "来自内置固定名单（随版本预置），判定固定，不能人工改判" : "来自官方交易所名单（系统同步），判定固定，不能人工改判"}">${row.builtin_locked ? "内置固定" : "官方交易所"} · 不可改判</span></div>`
        : row.exchange_confirmed
          ? `<div class="exchange-confirm-control"><span class="tag">已人工确认</span><button class="ghost note-save" data-library-exchange-decision="reject" data-row-id="${row.id}" title="判错了？改成否定，该地址不再进入交易所过滤" type="button">改为否定</button><button class="ghost note-save" data-library-exchange-decision="reset" data-row-id="${row.id}" title="清除人工结论，回到待确认" type="button">重置</button></div>`
          : row.exchange_rejected
            ? `<div class="exchange-confirm-control"><span class="tag warn">已人工否定</span><button class="secondary note-save" data-library-exchange-decision="confirm" data-row-id="${row.id}" title="判错了？改成确认为交易所" type="button">改为交易所</button><button class="ghost note-save" data-library-exchange-decision="reset" data-row-id="${row.id}" title="清除人工结论，回到待确认" type="button">重置</button></div>`
            : `<div class="exchange-confirm-control"><span class="tag warn">待人工确认</span><button class="secondary note-save" data-library-exchange-decision="confirm" data-row-id="${row.id}" type="button">确认交易所</button><button class="ghost note-save" data-library-exchange-decision="reject" data-row-id="${row.id}" type="button">否定交易所</button></div>`;
    const publicControl = row.builtin_locked
      ? isLibraryPublicRow(row)
        ? `<div class="public-confirm-control"><span class="tag public-tag" title="内置固定名单：公共地址，查询时查到即终止">公共地址（内置）</span></div>`
        : ""
      : `<div class="public-confirm-control">${isLibraryPublicRow(row)
      ? `<span class="tag public-tag" title="人工标记的公共地址：查询时作为关联终点，查到即截止">公共地址</span><button class="ghost note-save" data-public-decision="unmark" data-address="${esc(row.address)}" title="取消公共地址标记：只移除 PUBLIC 分类，不影响原有分类" type="button">取消公共标记</button>`
      : `<button class="ghost note-save" data-public-decision="mark" data-address="${esc(row.address)}" title="公共地址（中转、发币池、公共充值地址等）会和大量不确定钱包往来；标记后查询时作为关联终点，查到即截止" type="button">标为公共地址</button>`}</div>`;
    const bookCell = row.book ? `<span class="tag">${esc(row.book)}</span>` : "-";
    const categories = (row.categories && row.categories.length ? row.categories : [row.category]).filter(Boolean);
    // 「交易所（系统）/验证者（系统）」标签本身已写明系统分类，避免再并列一个「系统」标签。
    const hasSystemRole = categories.includes("EXCHANGE") || categories.includes("VALIDATOR");
    const displayCategories = categories.filter((name) => !(hasSystemRole && (name === "系统" || name === "SYSTEM")));
    const chips = displayCategories.map((name) =>
      `<span class="lib-category" data-category="${esc(name)}">${esc(categoryLabel(name))}</span>`
    ).join("");
    // 标签是「组」的属性：单条地址只维护备注，改名在组标题上做。
    const labelCell = `<span class="label-text${row.label_custom ? "" : " is-default"}" title="${row.label_custom ? "组名（整组共用）" : `未命名，默认显示地址后四位（${esc(row.label)}）`}">${esc(row.label || "-")}</span>`;
    // 分类是「组」的属性：单条地址不单独改分类，改分类在组标题上做。
    const editorRow = "";
    // 按后四位搜索时，精确命中的那一行要一眼认出来：整行淡高亮 + 地址旁标注。
    const suffixHit = Boolean(state.librarySearch.trim())
      && librarySearchMatchKind(row, state.librarySearch.trim().toLowerCase()) === "suffix";
    return `<tr${suffixHit ? ' class="library-row-suffix-hit"' : ""}>
      <td class="selection-cell"><input type="checkbox" data-library-select value="${row.id}" aria-label="选择第 ${row.id} 条地址"${state.librarySelection.has(String(row.id)) ? " checked" : ""}${row.builtin_locked ? ' disabled title="内置固定名单地址，不能批量删除"' : ""}></td>
      <td class="mono address library-address-cell"><div class="address-main">${addressLink(row.address, shortAddr(row.address))}${suffixHit ? '<span class="library-suffix-tag">后四位匹配</span>' : ""}<button class="ghost copy-address" data-copy-address="${esc(row.address)}" title="复制完整地址" type="button">复制</button></div></td>
      <td class="library-label-cell">${labelCell}</td>
      <td><div class="category-chips">${chips}</div>${exchangeControl}${publicControl}</td>
      <td><div class="library-note-editor"><textarea data-library-note-input="${row.id}" maxlength="2000" placeholder="添加备注">${esc(row.note || "")}</textarea><button class="ghost note-save" data-save-library-note="${row.id}" type="button">保存</button></div></td>
      <td>${bookCell}</td><td>${librarySourceCell(row)}</td>
      <td>${row.builtin_locked
        ? '<button class="danger" disabled title="内置固定名单地址（随版本预置），不能删除">内置锁定</button>'
        : `<button class="danger" data-delete-address="${row.id}" type="button">删除</button>`}</td>
    </tr>${editorRow}`;
  }).join("");
  // 包一层 .table-wrap：列多时（地址 + 复制按钮）可横向滚动，避免名称/来源被挤成竖排。
  return `<div class="table-wrap"><table><thead><tr><th class="selection-cell"></th><th>地址</th><th>名称</th><th>分类</th><th>备注</th><th>地址库</th><th>来源</th><th></th></tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
}

// 地址库组内分页：预置验证者上千条时整组铺开会让浏览器卡死。
const LIBRARY_GROUP_PAGE_SIZE = 50;

function libraryPageInfo(groupId, total) {
  const pages = Math.max(1, Math.ceil(total / LIBRARY_GROUP_PAGE_SIZE));
  const raw = Number(state.libraryGroupPages.get(groupId)) || 1;
  const current = Math.min(Math.max(1, raw), pages);
  return { current, pages, start: (current - 1) * LIBRARY_GROUP_PAGE_SIZE };
}

function libraryPagerHtml(groupId, info, total) {
  if (info.pages <= 1) return "";
  const shown = Math.min(LIBRARY_GROUP_PAGE_SIZE, total - info.start);
  const disabled = (flag) => (flag ? " disabled" : "");
  return `<div class="library-pager" data-library-pager="${groupId}">
    <span>第 <b>${info.current}</b> / ${info.pages} 页 · 共 ${total} 个地址，本页 ${shown} 个（每页 ${LIBRARY_GROUP_PAGE_SIZE} 条）</span>
    <div class="library-pager-actions">
      <button class="ghost" data-library-page="first"${disabled(info.current === 1)} type="button">首页</button>
      <button class="ghost" data-library-page="prev"${disabled(info.current === 1)} type="button">上一页</button>
      <button class="ghost" data-library-page="next"${disabled(info.current === info.pages)} type="button">下一页</button>
      <button class="ghost" data-library-page="last"${disabled(info.current === info.pages)} type="button">末页</button>
    </div>
  </div>`;
}

function turnLibraryPage(action, groupId) {
  const total = (state.libraryGroupIndex.get(groupId) || []).length;
  if (!total) return;
  const info = libraryPageInfo(groupId, total);
  let next = info.current;
  if (action === "first") next = 1;
  else if (action === "prev") next = info.current - 1;
  else if (action === "next") next = info.current + 1;
  else if (action === "last") next = info.pages;
  state.libraryGroupPages.set(groupId, Math.min(Math.max(1, next), info.pages));
  renderLibraryList();
}

function libraryTable(rows) {
  if (!rows.length) {
    return state.bookFilter
      ? `<div class="placeholder">地址库「${esc(state.bookFilter)}」里没有地址。</div>`
      : '<div class="placeholder">地址库为空。可通过上方单个添加或导入 TXT/CSV/JSON。</div>';
  }
  const groups = new Map();
  rows.forEach((row) => {
    // 默认标签是地址后四位，逐条都不同；未人工命名的地址仍按分类归组，
    // 避免地址库清单被拆成上百个单条分组。
    const customLabel = Boolean(row.label_custom);
    const label = (customLabel ? row.label : `${categoryLabel(row.category)} · 未命名`).trim();
    // 标签组按「组名」归并：同一组的地址分类可以不同（分类是地址属性，不是组属性）。
    // 「只为写备注而建」的记录单独成组：备注是角色标注，不是入库动作，
    // 混进「其他地址库」会让人以为备注一下就被移库并新建了一个库。
    const key = row.note_only
      ? "noteonly\u0000仅备注"
      : row.book
        ? `book\u0000${row.book}`
        : customLabel
          ? `label\u0000${label}`
          : `category\u0000${row.category}`;
    if (!groups.has(key)) {
      groups.set(key, {
        label: row.note_only ? "仅备注 · 未归入任何地址库" : (row.book || label),
        book: row.note_only ? "" : (row.book || ""),
        categories: new Set(),
        // 组的主分类（第一条记录的主分类）：整组改分类时默认只勾它，
        // 避免“把 其他 换成 群友”时忘了取消而变成多分类。
        primaryCategory: row.category,
        // 只有「自建库」和人工命名的标签组可以整组改名；未命名分类组不动。
        canRename: Boolean(!row.note_only && (row.book || customLabel)),
        rows: [],
      });
    }
    groups.get(key).categories.add(row.category);
    groups.get(key).rows.push(row);
  });
  state.libraryGroupIndex.clear();
  return `<div class="library-groups">${[...groups.values()].map((group, index) => {
    const groupId = `library-group-${index}`;
    // 搜索时自动展开命中的组：不然用户搜到了地址，却看到一组折叠的标题，
    // 还得挨个点开才能看见那一行——「搜到了却看不到」比搜不到更让人困惑。
    const searching = Boolean(state.librarySearch.trim());
    const expanded = searching || state.libraryGroupsOpen.has(groupId);
    // 组 → 全部行 ID：翻页只影响这一页，全选 / 统计仍按整组算。
    state.libraryGroupIndex.set(groupId, group.rows.map((row) => String(row.id)));
    const pageInfo = libraryPageInfo(groupId, group.rows.length);
    const pageRows = group.rows.slice(pageInfo.start, pageInfo.start + LIBRARY_GROUP_PAGE_SIZE);
    const groupCategories = [...group.categories];
    const categoryTag = group.book
      ? '<span class="lib-category book-tag">自建库</span>'
      : groupCategories.length === 1
        ? `<span class="lib-category" data-category="${esc(groupCategories[0])}">${esc(categoryLabel(groupCategories[0]))}</span>`
        : '<span class="lib-category">多分类</span>';
    const kind = group.book ? "book" : "label";
    const renaming = Boolean(state.groupRename)
      && state.groupRename.kind === kind
      && state.groupRename.name === group.label;
    let renameControl = "";
    let categoryControl = "";
    if (renaming) {
      renameControl = `<div class="group-rename-editor"><input data-group-rename-input maxlength="160" value="${esc(group.label)}" autocomplete="off" aria-label="新的组名"><button class="secondary note-save" data-save-group-rename data-group-kind="${kind}" data-group-name="${esc(group.label)}" type="button">保存</button><button class="ghost note-save" data-cancel-group-rename type="button">取消</button></div>`;
    } else if (group.canRename) {
      renameControl = `<button class="ghost note-save group-rename" data-rename-group data-group-kind="${kind}" data-group-name="${esc(group.label)}" title="整组改名：这一组的所有地址一起更新" type="button">改名</button>`;
    }
    // 整组改分类：分类是「组」的属性，单条地址不再单独改分类。
    const editingCategory = Boolean(state.groupCategory)
      && state.groupCategory.kind === kind
      && state.groupCategory.name === group.label;
    // 只有真正的「组」（自建库 / 人工命名的标签组）能整组改分类；
    // 未命名地址是按分类兜底归到一起的，分类本身就是它的分组依据。
    let categoryEditor = "";
    if (!group.canRename) categoryControl = "";
    else if (editingCategory) {
      // 编辑器单独占一行，避免把组标题挤变形。
      categoryEditor = `<div class="group-category-editor"><div class="group-category-title">整组改分类：勾一个就是整组替换成该分类，勾多个表示同时属于多个分类；交易所/验证者地址会跳过</div><div class="category-editor-choices">${state.categories.map((item) =>
        `<label><input type="checkbox" data-group-category-choice value="${esc(item.name)}"${item.name === group.primaryCategory ? " checked" : ""}>${esc(categoryLabel(item.name))}</label>`
      ).join("")}</div><div class="category-editor-actions"><button class="secondary note-save" data-save-group-categories data-group-kind="${kind}" data-group-name="${esc(group.label)}" type="button">保存分类</button><button class="ghost note-save" data-cancel-group-categories type="button">取消</button></div></div>`;
    } else {
      categoryControl = `<button class="ghost note-save group-category" data-edit-group-categories data-group-kind="${kind}" data-group-name="${esc(group.label)}" data-group-book="${esc(group.book)}" title="整组改分类：这一组的所有地址一起更新" type="button">改分类</button>`;
    }
    // 组内手动添加地址：展开明细后就能用，不用先导出再导入。
    const addingHere = Boolean(state.groupAdd)
      && state.groupAdd.kind === kind
      && state.groupAdd.name === group.label;
    const addAttrs = `data-group-kind="${kind}" data-group-name="${esc(group.label)}" data-group-book="${esc(group.book)}" data-group-category="${esc(group.primaryCategory || "")}" data-group-can-rename="${group.canRename ? "1" : "0"}"`;
    let addBar = `<div class="group-add-bar"><button class="ghost" data-group-add ${addAttrs} type="button">＋ 手动添加地址</button><small>加到「${esc(group.label)}」；重复地址会提示，可勾选“移过来”把它从别的组转到本组</small></div>`;
    // 「仅备注」不是地址库：这些地址只是在扫描结果里被写过备注，从未入库。
    // 给一个一键归库的入口，否则它们会一直悬在这里，用户以为"备注后建库却没带进去"。
    if (group.rows.every((row) => row.note_only)) {
      const ids = group.rows.map((row) => String(row.id)).join(",");
      addBar = `<div class="group-add-bar note-only-bar"><button class="secondary" data-note-only-adopt="${ids}" type="button">把这 ${group.rows.length} 个地址归入地址库</button><small>这些地址只写过备注、从未入过库。建库时如果它们不在当时的「关联地址」结果里，就不会被自动带入——在这里可以一次性归进去（备注与分类保留）。</small></div>`;
    }
    const addEditor = addingHere
      ? `<div class="group-add-editor"><textarea data-group-add-input rows="3" placeholder="每行一个 SS58 地址，也支持逗号 / 空格分隔（一次最多 200 个）" aria-label="要添加的地址"></textarea><input data-group-add-note maxlength="2000" autocomplete="off" placeholder="备注（选填，只写给这次新加的地址）" aria-label="新地址的备注"><label class="group-add-move"><input type="checkbox" data-group-add-move> 已在别的组的地址也移到本组（改它的组名/分类，备注保留）</label><div class="group-add-actions"><button class="secondary note-save" data-save-group-add ${addAttrs} type="button">添加到本组</button><button class="ghost note-save" data-cancel-group-add type="button">取消</button></div><small>地址格式不对会逐个提示；加入后可点「撤回上次导入」一次性撤销这次添加。${isExchangeGroupLabel(group.label) ? "本组是人工交易所结论组，加进来的地址会同步标为" + esc(group.label) + "。" : ""}</small></div>`
      : "";
    return `<section class="library-group"><div class="library-group-head"><button class="library-group-toggle" data-library-toggle="${groupId}" aria-expanded="${expanded}" type="button"><span><b>${esc(group.label)}</b>${categoryTag}</span><span>${group.rows.length} 个地址 <span class="group-chevron">⌄</span></span></button><div class="library-group-actions"><label class="group-select" title="全选「${esc(group.label)}」这一组的 ${group.rows.length} 个地址"><input type="checkbox" data-group-select="${groupId}" aria-label="全选「${esc(group.label)}」组地址">全选本组</label><span class="group-selected" data-group-selected="${groupId}"></span>${categoryControl}${renameControl}</div></div>${categoryEditor}<div class="library-group-details${expanded ? "" : " hidden"}" data-library-details="${groupId}">${addBar}${addEditor}${libraryRowsTable(pageRows)}${libraryPagerHtml(groupId, pageInfo, group.rows.length)}</div></section>`;
  }).join("")}</div>`;
}

function updateLibrarySelection() {
  // 选中状态存在 state.librarySelection 里（按 ID），所以翻页不会丢勾选；
  // 内置固定名单的行不可选，统计时排除。
  const selectable = (state.library || []).filter((row) => !row.builtin_locked);
  const selectableIds = new Set(selectable.map((row) => String(row.id)));
  for (const id of [...state.librarySelection]) {
    if (!selectableIds.has(id)) state.librarySelection.delete(id);
  }
  const selected = state.librarySelection.size;
  const button = $("#delete-selected");
  button.disabled = selected === 0;
  button.textContent = `删除所选 (${selected})`;
  // 导出选中：只导出勾选的行，没勾选时禁用（避免又变成“点了一下导出全部”）。
  const exportSelected = $("#export-library-selected");
  if (exportSelected) {
    exportSelected.disabled = selected === 0;
    exportSelected.textContent = `导出选中 (${selected})`;
    exportSelected.title = selected
      ? `只导出勾选的 ${selected} 个地址（当前格式）`
      : "先在列表里勾选地址，再导出选中的部分";
  }

  const selectAll = $("#select-all-addresses");
  if (selectAll) {
    selectAll.checked = selectable.length > 0 && selected === selectable.length;
    selectAll.indeterminate = selected > 0 && selected < selectable.length;
  }
  // 每个标签组自己的「全选本组」：按整组（跨页）统计，不是只算当前页。
  state.libraryGroupIndex.forEach((ids, groupId) => {
    const allowed = ids.filter((id) => selectableIds.has(id));
    const checked = allowed.filter((id) => state.librarySelection.has(id)).length;
    const toggle = document.querySelector(`[data-group-select="${groupId}"]`);
    if (toggle) {
      toggle.checked = allowed.length > 0 && checked === allowed.length;
      toggle.indeterminate = checked > 0 && checked < allowed.length;
    }
    const counter = document.querySelector(`[data-group-selected="${groupId}"]`);
    if (counter) counter.textContent = checked ? `已选 ${checked}` : "";
  });
}

// 地址库清单的三重筛选：按地址库(book)、按系统角色(公共地址/交易所/验证者)、按关键词。
// 标记过的地址（如「公共地址」）因此能在清单里被搜到 / 按角色筛出，解决“标了却找不到”的问题。

// 地址的「后四位」是这套工具里最常用的人工识别方式：界面到处用 `5D3i…b8D1`
// 这种掩码展示，用户记住的往往就是尾巴那 4 位。所以搜索时先按后缀精确匹配，
// 命中就把「只可能是系统角色、不是我要找的那个」排在后面。
//
// 关键区别（实测）：子串匹配会把 `Thor` 这种看起来像后缀的词也匹配到
// 「AddressThorXXX」中间去，返回并非同一个地址的结果。这里把两种命中分开：
//   前缀/子串命中 → 普通结果
//   后缀精确命中 → 置顶，并标注「匹配后四位」
const LIBRARY_SUFFIX_MIN = 4;

function librarySearchMatchKind(row, query) {
  if (!query) return "";
  const address = String(row.address || "").toLowerCase();
  // 输入全是地址字符且长度够 → 先试后缀
  if (query.length >= LIBRARY_SUFFIX_MIN && query.length <= address.length) {
    if (address.endsWith(query)) return "suffix";
  }
  return "";
}

function libraryRowMatchesFilters(row) {
  if (state.bookFilter && (row.book || "") !== state.bookFilter) return false;
  if (state.libraryRole) {
    const cats = (row.categories && row.categories.length ? row.categories : [row.category]).filter(Boolean);
    if (!cats.includes(state.libraryRole)) return false;
  }
  const q = state.librarySearch.trim().toLowerCase();
  if (q) {
    const hay = [
      row.address,
      row.label || "",
      row.book || "",
      row.note || "",
      (row.categories || []).join(" "),
    ].join(" ").toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

// 让「后四位」命中的排到最前，其余保持原有顺序（稳定排序）。
function sortLibraryRowsBySearch(rows) {
  const q = state.librarySearch.trim().toLowerCase();
  if (q.length < LIBRARY_SUFFIX_MIN) return rows;
  const suffix = [];
  const rest = [];
  for (const row of rows) {
    (librarySearchMatchKind(row, q) === "suffix" ? suffix : rest).push(row);
  }
  if (!suffix.length) return rows;
  return [...suffix, ...rest];
}

function renderLibraryList() {
  const matched = state.library.filter(libraryRowMatchesFilters);
  const rows = sortLibraryRowsBySearch(matched);
  const total = state.library.length;
  $("#library-count").textContent = rows.length === total
    ? `${total} 条`
    : `${rows.length} / ${total} 条`;
  renderLibrarySearchHint(matched, rows);
  if (!rows.length) {
    $("#library-table").innerHTML = total
      ? '<div class="placeholder">没有匹配的地址。试试调整搜索词、地址库或角色筛选。</div>'
      : '<div class="placeholder">地址库为空。可通过上方单个添加或导入 TXT/CSV/JSON。</div>';
  } else {
    $("#library-table").innerHTML = libraryTable(rows);
  }
  renderMergePanel();
  renderInterlinkGroups();
  updateLibrarySelection();
}

// 搜索框下方的一行说明：命中几条、是不是按后四位精确匹配。
// 不写清楚的话，用户无法判断「搜出来这条是不是我要找的那个地址」。
function renderLibrarySearchHint(matched, rows) {
  const hint = $("#library-search-hint");
  if (!hint) return;
  const q = state.librarySearch.trim();
  if (!q) {
    hint.textContent = "";
    hint.classList.add("hidden");
    return;
  }
  hint.classList.remove("hidden");
  const suffixHits = rows.filter((row) => librarySearchMatchKind(row, q.toLowerCase()) === "suffix").length;
  if (suffixHits) {
    const extra = rows.length > suffixHits ? `，另有 ${rows.length - suffixHits} 条其他字段命中` : "";
    hint.textContent = `按地址后四位匹配到 ${suffixHits} 个地址（已置顶）${extra}。`;
  } else if (q.length >= LIBRARY_SUFFIX_MIN && /^[a-zA-Z0-9]+$/.test(q)) {
    // 看起来像在找后缀但没命中，要明确说「没有这个后缀」，而不是让人盯着空列表猜。
    hint.textContent = rows.length
      ? `没有以「${q}」结尾的地址；下面 ${rows.length} 条是名称/备注等其他字段命中。`
      : `没有以「${q}」结尾的地址，也没有其他字段命中。`;
  } else {
    hint.textContent = `命中 ${rows.length} 条。`;
  }
}


// -- 地址关联明细检索（0.6.25） -------------------------------------------
// 两种用法共用一套表单：选地址库 = 找 A 和库里哪些地址有往来；
// 填第二个地址 = 查 A、B 之间的直接转账，没有直连就顺着流水找中间地址。
function interlinkSignature() {
  return mergeableGroups()
    .map((group) => `${group.kind}:${group.name}:${group.count}`)
    .join("|");
}

function renderInterlinkGroups() {
  const select = $("#interlink-group");
  if (!select) return;
  const signature = interlinkSignature();
  if (select.dataset.signature === signature) return;
  const groups = mergeableGroups();
  const previous = select.value;
  select.dataset.signature = signature;
  if (!groups.length) {
    select.innerHTML = `<option value="">地址库里还没有分组</option>`;
    return;
  }
  select.innerHTML = groups
    .map((group) => `<option value="${esc(mergeKey(group.kind, group.name))}">${esc(group.name)}（${group.count} 条）</option>`)
    .join("");
  if (groups.some((group) => mergeKey(group.kind, group.name) === previous)) {
    select.value = previous;
  }
}

function syncInterlinkMode() {
  const mode = $("#interlink-mode")?.value || "group";
  $("#interlink-group-field")?.classList.toggle("hidden", mode !== "group");
  $("#interlink-target-field")?.classList.toggle("hidden", mode !== "address");
}

// 所有时间统一按北京时间（东八区）显示：
// 库里和接口里的时间可能是“没有时区尾巴”的 UTC 字符串，new Date() 会把它当本地
// 时间解析，导致显示早 8 小时、记录看着对不上。这里先补 Z 再固定按 Asia/Shanghai 格式化。
function formatBeijing(date) {
  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const pick = (type) => (parts.find((part) => part.type === type) || {}).value || "";
  return `${pick("year")}/${pick("month")}/${pick("day")} ${pick("hour")}:${pick("minute")}:${pick("second")}`;
}

function bjTime(value) {
  if (value === null || value === undefined || value === "") return "-";
  const text = String(value).trim();
  if (!text) return "-";
  // 纯数字：秒或毫秒时间戳
  if (/^\d+(?:\.\d+)?$/.test(text)) {
    const num = Number(text);
    if (!Number.isFinite(num)) return text;
    const date = new Date(num < 1e12 ? num * 1000 : num);
    return Number.isNaN(date.getTime()) ? text : formatBeijing(date);
  }
  const hasZone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(text);
  const normalized = hasZone ? text : `${text.replace(" ", "T")}Z`;
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return text;
  return formatBeijing(date);
}

function interlinkTime(value) {
  return bjTime(value);
}

function historyTime(value) {
  return bjTime(value);
}

function interlinkAmount(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "0";
  return new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 4 }).format(parsed);
}

function interlinkMemberLabel(address) {
  const row = state.library.find((item) => item.address === address);
  if (!row) return "";
  const group = row.book || (row.label_custom ? row.label : "") || categoryLabel(row.category);
  return group ? `${group}` : "";
}

function interlinkSummaryTable(rows) {
  const body = rows
    .map(
      (row) => `<tr>
        <td><code>${esc(shortAddr(row.address))}</code><button class="ghost copy-address" type="button" data-copy-address="${esc(row.address)}" title="复制完整地址">复制</button></td>
        <td>${esc(row.label || "—")}${row.group && row.group !== row.label ? ` <small>${esc(row.group)}</small>` : ""}</td>
        <td class="interlink-dir-in">${interlinkAmount(row.in_tao)}</td>
        <td class="interlink-dir-out">${interlinkAmount(row.out_tao)}</td>
        <td>${number(row.tx_count)}</td>
        <td class="mono">${esc(interlinkTime(row.last_seen))}</td>
      </tr>`
    )
    .join("");
  return `<table class="interlink-table"><thead><tr><th>地址</th><th>标签</th><th>流入 TAO</th><th>流出 TAO</th><th>笔数</th><th>最近一次</th></tr></thead><tbody>${body}</tbody></table>`;
}

function interlinkTxTable(rows) {
  const body = rows
    .map((tx) => {
      const out = tx.direction === "out";
      const arrow = out ? "流出 →" : "← 流入";
      return `<tr>
        <td class="mono">${esc(interlinkTime(tx.timestamp))}</td>
        <td class="${out ? "interlink-dir-out" : "interlink-dir-in"}">${arrow}</td>
        <td><code>${esc(shortAddr(tx.counterparty))}</code>${interlinkMemberLabel(tx.counterparty) ? ` <small>${esc(interlinkMemberLabel(tx.counterparty))}</small>` : ""}</td>
        <td class="mono">${interlinkAmount(tx.amount_tao)}</td>
        <td class="mono">${number(tx.block_number || 0)}</td>
        <td class="mono">${tx.tx_hash ? esc(`${String(tx.tx_hash).slice(0, 12)}…`) : "—"}</td>
        <td>${tx.source === "local" ? "本地" : "Taostats"}</td>
      </tr>`;
    })
    .join("");
  return `<table class="interlink-table"><thead><tr><th>时间（北京）</th><th>方向</th><th>对手地址</th><th>金额 TAO</th><th>区块</th><th>交易哈希</th><th>来源</th></tr></thead><tbody>${body}</tbody></table>`;
}

function interlinkPathCard(path) {
  const nodes = path.nodes || [];
  const steps = path.steps || [];
  const chain = [];
  nodes.forEach((node, index) => {
    const group = interlinkMemberLabel(node);
    chain.push(
      `<span class="interlink-node"><code>${esc(shortAddr(node))}</code>${group ? `<small>${esc(group)}</small>` : ""}</span>`
    );
    const step = steps[index];
    if (!step) return;
    const forward = step.from === node;
    chain.push(
      `<span class="interlink-step"><span>${forward ? "→" : "←"}</span><b>${interlinkAmount(step.amount_tao)}</b><span>${esc(interlinkTime(step.timestamp))}</span></span>`
    );
  });
  return `<div class="interlink-path"><div class="interlink-path-chain">${chain.join("")}</div></div>`;
}

function renderInterlink(data) {
  const box = $("#interlink-result");
  if (!box) return;
  const stats = data.stats || {};
  const transactions = data.transactions || [];
  const summary = data.summary || [];
  const paths = data.paths || [];
  const notes = data.notes || [];
  const parts = [];

  const cacheNote = stats.cached ? `，缓存命中 ${stats.cached} 次` : "";
  parts.push(`<div class="interlink-stats">
      <span>命中地址 <b>${number(data.matched_addresses || 0)}</b></span>
      <span>转账明细 <b>${number(transactions.length)}</b></span>
      ${paths.length ? `<span>关联链路 <b>${number(paths.length)}</b></span>` : ""}
      <span>请求 <b>${number(stats.requests || 0)}</b>${cacheNote}</span>
      <span>${stats.truncated ? "结果可能不完整（预算 / 限速）" : "已查完当前范围"}</span>
      <span>对比地址 <b>${number(stats.target_count || 0)}</b></span>
    </div>`);

  if (notes.length) {
    parts.push(`<ul class="interlink-notes">${notes.map((note) => `<li>${esc(note)}</li>`).join("")}</ul>`);
  }

  if (summary.length) {
    parts.push(`<div class="interlink-block"><h4>有往来的地址<span>按往来金额排序</span></h4>${interlinkSummaryTable(summary)}</div>`);
  }
  if (transactions.length) {
    parts.push(`<div class="interlink-block"><h4>转账明细<span>共 ${number(transactions.length)} 笔，按时间倒序</span></h4>${interlinkTxTable(transactions)}</div>`);
  }
  if (paths.length) {
    parts.push(
      `<div class="interlink-block"><h4>关联链路<span>没有直接转账，以下是经过中间地址的路径</span></h4>${paths.map(interlinkPathCard).join("")}</div>`
    );
  }
  if (!summary.length && !paths.length) {
    const mode = data.mode === "group" ? "这个地址和该地址库" : "这两个地址";
    parts.push(
      `<div class="interlink-empty">在已查到的范围内，${mode}之间没有发现转账。<br>可以调高「翻页上限」再查一次（会多消耗几次 Taostats 请求），或确认两个地址是否真的有过直接往来。</div>`
    );
  }
  box.innerHTML = parts.join("");
  box.classList.remove("hidden");
}

async function runInterlink() {
  const button = $("#run-interlink");
  if (!button || button.disabled) return;
  const mode = $("#interlink-mode").value;
  const source = $("#interlink-source").value.trim();
  if (!source) {
    toast("先填写地址 A。", true);
    $("#interlink-source").focus();
    return;
  }
  const payload = {
    source,
    max_hops: Math.min(state.maxDepth, Math.max(2, Number($("#interlink-hops").value) || state.defaultDepth)),
    max_pages: Math.min(state.maxDepth, Math.max(1, Number($("#interlink-max-pages").value) || state.defaultDepth)),
    min_tao: Math.max(0, Number($("#interlink-min-tao").value) || 0),
    use_local: true,
    use_taostats: true,
  };
  if (mode === "group") {
    const value = $("#interlink-group").value;
    if (!value) {
      toast("地址库里还没有可选的分组。", true);
      return;
    }
    const index = value.indexOf(":");
    payload.group_kind = value.slice(0, index);
    payload.group_name = value.slice(index + 1);
  } else {
    const target = $("#interlink-target").value.trim();
    if (!target) {
      toast("填写地址 B，或者把「比什么」切回地址库。", true);
      $("#interlink-target").focus();
      return;
    }
    payload.target = target;
  }

  const original = button.textContent;
  button.disabled = true;
  button.textContent = "检索中…";
  try {
    const response = await fetch("/api/interlink", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "检索失败");
    renderInterlink(data);
    if (!(data.transactions || []).length && !(data.paths || []).length) {
      toast("没有查到转账；看结果区的说明调整设置。", false);
    }
  } catch (error) {
    toast(String(error.message || error), true);
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

// -- 合并群组 --------------------------------------------------------------
// 扫描同一个种子时，同一批地址可能被分到几个库里（交叉命中），其实是一伙人。
// 合并后统一挂到一个库下，分类/备注/交易所结论都保留，可撤回。
function mergeableGroups() {
  const map = new Map();
  state.library.forEach((row) => {
    // 未命名的分类兜底组没有稳定组名，不参与合并，避免误并。
    if (!row.book && !row.label_custom) return;
    const kind = row.book ? "book" : "label";
    const name = row.book || row.label;
    const key = `${kind}\u0000${name}`;
    if (!map.has(key)) map.set(key, { kind, name, count: 0, categories: new Set() });
    const group = map.get(key);
    group.count += 1;
    group.categories.add(row.category);
  });
  return [...map.values()].sort((a, b) => b.count - a.count);
}

function mergeKey(kind, name) {
  // 不能拿 \u0000 当分隔符：它写进 HTML 属性会被浏览器替换掉，勾选状态就对不上了。
  return `${kind}:${name}`;
}

function mergePickedGroups() {
  return mergeableGroups().filter((group) => state.merge.picked.has(mergeKey(group.kind, group.name)));
}

function renderMergePanel() {
  const panel = $("#merge-panel");
  if (!panel) return;
  if (!state.merge.open) {
    panel.classList.add("hidden");
    panel.innerHTML = "";
    return;
  }
  panel.classList.remove("hidden");
  const groups = mergeableGroups();
  // 已经不存在（被删/被并）的勾选要清掉，避免提交时找不到组。
  state.merge.picked = new Set(
    [...state.merge.picked].filter((key) => groups.some((item) => mergeKey(item.kind, item.name) === key))
  );
  const picked = mergePickedGroups();
  const total = picked.reduce((sum, item) => sum + item.count, 0);
  const inheritName = state.merge.inheritName || "";
  panel.innerHTML = `<div class="merge-head"><div><b>合并群组</b><small>勾选两个以上的地址库 / 标签组，合并成一个库；分类、备注、交易所人工结论都保留，合并后可「撤回上次导入」还原。</small></div><button class="ghost" data-merge-cancel type="button">收起</button></div>
    <div class="merge-groups">${groups.map((group) => `<label class="merge-group"><input type="checkbox" data-merge-pick="${esc(mergeKey(group.kind, group.name))}"${state.merge.picked.has(mergeKey(group.kind, group.name)) ? " checked" : ""}><span class="merge-group-name">${esc(group.name)}</span><span class="merge-group-kind">${group.kind === "book" ? "自建库" : "标签组"}</span><span class="merge-group-count">${group.count} 个地址</span></label>`).join("") || '<div class="placeholder">还没有可合并的地址库或标签组。</div>'}</div>
    <div class="merge-name-row">
      <label class="merge-mode"><input type="radio" name="merge-mode" value="new"${state.merge.mode === "new" ? " checked" : ""}> 起个新名字</label>
      <input data-merge-name maxlength="60" autocomplete="off" placeholder="合并后的组名" value="${esc(state.merge.target || "")}"${state.merge.mode === "inherit" ? " disabled" : ""}>
      <label class="merge-mode"><input type="radio" name="merge-mode" value="inherit"${state.merge.mode === "inherit" ? " checked" : ""}> 沿用已有组名</label>
      <select data-merge-inherit aria-label="沿用哪个组名"${state.merge.mode === "inherit" && picked.length ? "" : " disabled"}>${picked.map((group) => `<option value="${esc(group.name)}"${group.name === inheritName ? " selected" : ""}>${esc(group.name)}</option>`).join("") || '<option value="">先勾选组</option>'}</select>
    </div>
    <div class="merge-actions"><button class="secondary note-save" data-merge-apply type="button"${picked.length < 2 ? " disabled" : ""}>合并${picked.length >= 2 ? `（${picked.length} 组 / ${total} 个地址）` : ""}</button><small data-merge-summary>${picked.length < 2 ? "至少勾选两个组" : `已选 ${picked.length} 组，共 ${total} 个地址`}</small></div>`;
}

function refreshMergePanelState() {
  // 勾选只刷新计数/按钮/下拉选项，不重建整块：输入框内容和滚动位置都不该被勾选打断。
  const panel = $("#merge-panel");
  if (!panel) return;
  const picked = mergePickedGroups();
  const total = picked.reduce((sum, item) => sum + item.count, 0);
  const apply = panel.querySelector("[data-merge-apply]");
  if (apply) {
    apply.disabled = picked.length < 2;
    apply.textContent = picked.length >= 2 ? `合并（${picked.length} 组 / ${total} 个地址）` : "合并";
  }
  const summary = panel.querySelector("[data-merge-summary]");
  if (summary) {
    summary.textContent = picked.length < 2 ? "至少勾选两个组" : `已选 ${picked.length} 组，共 ${total} 个地址`;
  }
  const select = panel.querySelector("[data-merge-inherit]");
  if (select) {
    const current = select.value;
    select.disabled = picked.length === 0;
    select.innerHTML = picked.map((item) => `<option value="${esc(item.name)}">${esc(item.name)}</option>`).join("")
      || '<option value="">先勾选组</option>';
    if (picked.some((item) => item.name === current)) select.value = current;
  }
}

function toggleMergePanel() {
  state.merge.open = !state.merge.open;
  if (state.merge.open) {
    state.merge.picked = new Set();
    state.merge.mode = "new";
    state.merge.target = "";
    state.merge.inheritName = "";
  }
  renderMergePanel();
  if (state.merge.open) $("[data-merge-name]")?.focus();
}

async function applyMerge(button) {
  const picked = mergePickedGroups();
  if (picked.length < 2) {
    toast("至少勾选两个组才能合并。", true);
    return;
  }
  const mode = state.merge.mode === "inherit" ? "inherit" : "new";
  const target = mode === "inherit"
    ? String($("[data-merge-inherit]")?.value || "").trim()
    : String($("[data-merge-name]")?.value || "").trim();
  if (!target) {
    toast("给合并后的组起个名字，或改成“沿用已有组名”。", true);
    return;
  }
  const total = picked.reduce((sum, item) => sum + item.count, 0);
  const names = picked.map((item) => `「${item.name}」`).join("、");
  if (!window.confirm(`合并 ${picked.length} 个组到「${target}」？\n\n来源：${names}\n合计 ${total} 个地址，合并后统一归到「${target}」这个库下。\n分类、备注、交易所人工结论都保留；合并后可用「撤回上次导入」还原。`)) return;
  button.disabled = true;
  try {
    const result = await api("/api/library/merge-groups", {
      method: "POST",
      body: JSON.stringify({
        sources: picked.map((item) => ({ kind: item.kind, name: item.name })),
        target,
      }),
    });
    state.merge = { open: false, picked: new Set(), mode: "new" };
    await loadLibrary();
    toast(`已把 ${result.groups} 个组合并成「${result.name}」，共 ${result.merged} 个地址。`);
  } catch (error) {
    toast(`合并失败：${error.message}`, true);
    button.disabled = false;
  }
}

function bookCard(book) {
  const categories = Object.entries(book.categories || {})
    .map(([key, count]) => `${categoryLabel(key)} ${count}`)
    .join(" / ");
  const meta = [
    book.seed ? `来源查询 ${shortAddr(book.seed)}` : "手工创建",
    categories,
    book.created_at ? historyTime(book.created_at) : "",
  ].filter(Boolean).join(" · ");
  return `<article class="book-card">
    <div class="book-card-head"><b title="${esc(book.name)}">${esc(book.name)}</b><span class="tag">${number(book.count)} 个地址</span></div>
    <small>${esc(meta)}</small>
    <div class="book-card-actions">
      <button class="ghost note-save" data-book-view="${esc(book.name)}" type="button">只看此库</button>
      <button class="ghost note-save" data-book-export="txt" data-book-name="${esc(book.name)}" type="button">导出 TXT</button>
      <button class="ghost note-save" data-book-export="csv" data-book-name="${esc(book.name)}" type="button">导出 CSV</button>
      <button class="danger note-save" data-book-dissolve="${esc(book.name)}" type="button">解散</button>
    </div>
  </article>`;
}

function bookMatchesQuickSearch(book, query) {
  const needle = String(query || "").trim().toLocaleLowerCase("zh-CN");
  if (!needle) return true;
  const name = String(book?.name || "").toLocaleLowerCase("zh-CN");
  if (name.includes(needle)) return true;
  const match = name.match(/^sn\s*(\d+)/i);
  const compact = needle.replace(/^sn/i, "").replace(/\s+/g, "");
  return /^\d+$/.test(compact) && match && Number(match[1]) === Number(compact);
}

function renderBooks() {
  const list = $("#book-list");
  if (!list) return;
  const books = state.books.filter((book) => bookMatchesQuickSearch(book, state.bookSearch));
  $("#book-count").textContent = state.bookSearch
    ? `${books.length} / ${state.books.length} 个`
    : `${state.books.length} 个`;
  list.innerHTML = books.length
    ? books.map(bookCard).join("")
    : `<div class="placeholder">${state.books.length ? "没有匹配的地址库，可输入 SN 编号或地址库名称。" : "还没有自建地址库。完成一次关联查询后，在结果区填写库名即可创建。"}</div>`;
}

function renderBookFilter() {
  const select = $("#book-filter");
  if (!select) return;
  select.innerHTML = '<option value="">全部地址库</option>' + state.books
    .map((book) => `<option value="${esc(book.name)}">${esc(book.name)}（${number(book.count)}）</option>`)
    .join("");
  if (state.books.some((book) => book.name === state.bookFilter)) select.value = state.bookFilter;
  else {
    state.bookFilter = "";
    select.value = "";
  }
}

/* 「仅备注」地址归入地址库：这些地址只在扫描结果里被备注过，从未入库。
   建库时它们若不在当时的关联结果里就不会被带入，这里给一次性归库的入口。 */
async function adoptNoteOnlyRows(idList, button) {
  const ids = String(idList || "").split(",").map((v) => v.trim()).filter(Boolean);
  if (!ids.length) return;
  const target = window.prompt(
    `把选中的 ${ids.length} 个地址归入哪个地址库？\n\n填已有库名（如 DSV），或输入一个新名字来新建。`,
    ""
  );
  if (target === null) return;
  const name = String(target).trim();
  if (!name) { toast("地址库名称不能为空。", true); return; }
  button.disabled = true;
  try {
    const result = await api("/api/library/note-only-adopt", {
      method: "POST",
      body: JSON.stringify({ ids: ids.map(Number), book: name }),
    });
    const parts = [`归入 ${result.adopted} 个`];
    if (result.skipped) parts.push(`跳过 ${result.skipped} 个（已是系统角色或已在别的库）`);
    toast(`已把 ${parts.join("，")} 归入地址库「${result.book}」。`, false);
    await loadLibrary();
  } catch (error) {
    toast(`归入地址库失败：${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}

function selectBook(name) {
  state.bookFilter = name || "";
  renderBookFilter();
  renderLibraryList();
  if (state.bookFilter) toast(`只看地址库「${state.bookFilter}」。`);
}

function selectLibraryRole(role) {
  state.libraryRole = role || "";
  renderLibraryList();
}

function setLibrarySearch(value) {
  state.librarySearch = value || "";
  renderLibraryList();
}

async function exportBook(name, format) {
  try {
    const response = await fetch(`/api/library/books/${encodeURIComponent(name)}/export?format=${encodeURIComponent(format)}`);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || `导出失败 (${response.status})`);
    }
    const blob = await response.blob();
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `${name}.${format}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    toast(`地址库「${name}」已导出为 ${format.toUpperCase()}。`);
  } catch (error) {
    toast(`地址库导出失败：${error.message}`, true);
  }
}

async function dissolveBook(name) {
  const book = state.books.find((item) => item.name === name);
  const count = book ? book.count : 0;
  if (!window.confirm(`确定解散地址库「${name}」？\n\n库里的 ${count} 个地址会一起从已知地址库删除，清单里不再显示。\n误删可以点「撤回上次导入」连库带地址恢复。`)) return;
  try {
    const result = await api(`/api/library/books/${encodeURIComponent(name)}`, { method: "DELETE" });
    if (state.bookFilter === name) state.bookFilter = "";
    await loadLibrary();
    toast(`已解散地址库「${name}」，删除 ${result.deleted} 个地址（可用「撤回上次导入」恢复）。`);
  } catch (error) {
    toast(`解散失败：${error.message}`, true);
  }
}

// -- 地址库分类：大V / 群友 / 其他 + 自建 ---------------------------------
const NEW_CATEGORY = "__new__";

function categoryLabel(value) {
  return ({
    EXCHANGE: "交易所（系统）",
    VALIDATOR: "验证者（系统）",
    PUBLIC: "公共地址（系统）",
    SYSTEM: "系统",
  })[value] || value || "未分类";
}

function categoryOptionsMarkup(selected) {
  const options = state.categories.map((item) => {
    const suffix = item.count ? ` · ${number(item.count)}` : "";
    const isSelected = item.name === selected ? " selected" : "";
    return `<option value="${esc(item.name)}"${isSelected}>${esc(item.name)}${suffix}</option>`;
  });
  return options.join("") + `<option value="${NEW_CATEGORY}">＋ 新建分类…</option>`;
}

function fillCategorySelects() {
  const names = state.categories.map((item) => item.name);
  document.querySelectorAll("[data-category-select]").forEach((select) => {
    const keep = names.includes(select.value) ? select.value : names[0] || "";
    select.innerHTML = categoryOptionsMarkup(keep);
  });
  fillImportCategorySelect();
}

/* 导入弹窗的分类下拉：不带「＋ 新建分类…」（那一步要走分类管理的确认流程），
   只列现有分类 + 一个「其他」兜底。 */
function fillImportCategorySelect() {
  const select = $("#import-category");
  if (!select) return;
  const names = state.categories.map((item) => item.name);
  const keep = names.includes(select.value) ? select.value : names.includes("其他") ? "其他" : names[0] || "";
  select.innerHTML = names
    .map((name) => `<option value="${esc(name)}"${name === keep ? " selected" : ""}>${esc(name)}</option>`)
    .join("");
}

function renderCategories() {
  const list = $("#category-list");
  if (!list) return;
  $("#category-count").textContent = `${state.categories.length} 个`;
  list.innerHTML = state.categories
    .map((item) => `<div class="category-item">
      <div><b>${esc(item.name)}</b><small>${number(item.count)} 个地址</small></div>
      ${item.builtin
        ? '<span class="tag">预置</span>'
        : `<button class="danger note-save" data-category-delete="${esc(item.name)}" type="button">删除</button>`}
    </div>`)
    .join("");
}

async function loadCategories() {
  try {
    const data = await api("/api/library/categories");
    state.categories = data.items || [];
    fillCategorySelects();
    renderCategories();
  } catch (_) {
    // 分类列表拉不到不影响主流程，下拉保留原有选项。
  }
}

async function createCategory(name) {
  const value = String(name || "").trim();
  if (!value) return "";
  try {
    const result = await api("/api/library/categories", {
      method: "POST",
      body: JSON.stringify({ name: value }),
    });
    await loadCategories();
    return result.name;
  } catch (error) {
    toast(`新增分类失败：${error.message}`, true);
    return "";
  }
}

async function promptNewCategory(select) {
  const name = window.prompt("新分类名称（最多 12 个字），例如：项目方、做市商", "");
  const created = await createCategory(name);
  if (created && select) {
    select.value = created;
    toast(`已新增分类「${created}」。`);
    if (select.id === "book-category") updateBookHint();
  } else {
    fillCategorySelects();
  }
}

async function deleteCategory(name) {
  const item = state.categories.find((entry) => entry.name === name);
  const count = item && item.count ? `（当前 ${item.count} 个地址）` : "";
  if (!window.confirm(`删除分类「${name}」${count}？\n\n该分类下的地址会回到“其他”，地址本身不会被删除。\n注意：删除分类只改分类归属，不影响地址库里的地址。`)) return;
  try {
    const result = await api(`/api/library/categories/${encodeURIComponent(name)}`, { method: "DELETE" });
    await loadCategories();
    await loadLibrary();
    toast(`已删除分类「${name}」，${result.moved_to_default} 个地址回到“其他”。`);
  } catch (error) {
    toast(`删除分类失败：${error.message}`, true);
  }
}

async function addCategoryFromPanel() {
  const input = $("#new-category-name");
  const name = input.value.trim();
  if (!name) { toast("请先填写分类名称。", true); input.focus(); return; }
  const created = await createCategory(name);
  if (created) {
    input.value = "";
    toast(`已新增分类「${created}」。`);
  }
}

async function loadLibrary() {
  try {
    if (!state.categories.length) await loadCategories();
    const [data, bookData, batch, seedInfo] = await Promise.all([
      api("/api/library"),
      api("/api/library/books").catch(() => ({ items: [] })),
      api("/api/library/last-import").catch(() => ({ item: null })),
      api("/api/library/seed-books").catch(() => ({ groups: 0, addresses: 0 })),
    ]);
    state.library = data.items;
    state.books = bookData.items || [];
    state.lastImport = batch.item;
    state.seedInfo = { groups: seedInfo.groups || 0, addresses: seedInfo.addresses || 0 };
    renderBooks();
    renderBookFilter();
    renderLibraryList();
    fillSyncGroupSelect();
    updateLibrarySelection();
    updateUndoButton();
    updateSeedButton();
    refreshExchangeSyncStatus();
    refreshSubnetOwnerSyncStatus();
  } catch (error) { toast(error.message, true); }
}

// -- 删除前的二次确认：把「要删的是什么」写清楚，避免误点 ------------------
function libraryGroupOf(row) {
  if (row.book) return row.book;
  if (row.label_custom) return row.label;
  return categoryLabel(row.category);
}

// 批量删除时按组汇总（自建库 / 标签组 / 分类兜底组），让人看清删的是哪几组。
function selectionSummary(ids) {
  const wanted = new Set(ids.map((id) => String(id)));
  const groups = new Map();
  state.library.forEach((row) => {
    if (!wanted.has(String(row.id))) return;
    const key = libraryGroupOf(row);
    groups.set(key, (groups.get(key) || 0) + 1);
  });
  const ordered = [...groups.entries()].sort((a, b) => b[1] - a[1]);
  const shown = ordered.slice(0, 6);
  const lines = shown.map(([name, count]) => `· ${name} ${count} 条`);
  const restCount = ordered.length - shown.length;
  if (restCount > 0) {
    const restRows = ordered.slice(6).reduce((sum, [, count]) => sum + count, 0);
    lines.push(`· 其余 ${restCount} 个组共 ${restRows} 条`);
  }
  return { groups: ordered.length, lines };
}

function deleteAddressConfirmText(row) {
  const lines = ["确定删除这条地址库记录？", "", `地址：${shortAddr(row.address)}`];
  if (row.label) {
    lines.push(`名称：${row.label}${row.book ? `（地址库「${row.book}」）` : ""}`);
  } else if (row.book) {
    lines.push(`地址库：${row.book}`);
  }
  const categories = (row.categories && row.categories.length ? row.categories : [row.category]).filter(Boolean);
  if (categories.length) lines.push(`分类：${categories.map(categoryLabel).join("、")}`);
  const note = String(row.note || "").trim();
  if (note) lines.push(`备注：${note.length > 40 ? `${note.slice(0, 40)}…` : note}`);
  lines.push("", "单条删除不可撤回（只有「解散地址库」能撤回）。");
  return lines.join("\n");
}

async function deleteLibraryAddress(rowId) {
  const row = state.library.find((item) => String(item.id) === String(rowId));
  const text = row ? deleteAddressConfirmText(row) : "确定删除这条地址库记录？此操作不可撤回。";
  if (!window.confirm(text)) return;
  try {
    await api(`/api/library/${rowId}`, { method: "DELETE" });
    await loadLibrary();
    toast("地址已删除。");
  } catch (error) { toast(error.message, true); }
}

async function saveLibraryNote(rowId, button) {
  const row = button.closest("tr");
  const input = row?.querySelector(`[data-library-note-input="${rowId}"]`);
  if (!input) return;
  button.disabled = true;
  try {
    await api(`/api/library/${rowId}`, {
      method: "PATCH",
      body: JSON.stringify({ note: input.value }),
    });
    const item = state.library.find((entry) => String(entry.id) === String(rowId));
    if (item) item.note = input.value;
    button.textContent = "已保存";
    window.setTimeout(() => { button.textContent = "保存"; }, 1400);
  } catch (error) { toast(`备注保存失败：${error.message}`, true); }
  finally { button.disabled = false; }
}

function startGroupRename(kind, name) {
  state.groupRename = { kind, name };
  renderLibraryList();
  const input = document.querySelector("[data-group-rename-input]");
  if (input) {
    input.focus();
    input.select();
  }
}

async function saveGroupRename(button) {
  const kind = button.dataset.groupKind;
  const oldName = button.dataset.groupName;
  const input = document.querySelector("[data-group-rename-input]");
  const value = (input?.value || "").trim();
  if (!value) { toast("组名不能为空；不想改名就点「取消」。", true); return; }
  if (value === oldName) { state.groupRename = null; renderLibraryList(); return; }
  button.disabled = true;
  try {
    if (kind === "book") {
      await api(`/api/library/books/${encodeURIComponent(oldName)}/rename`, {
        method: "POST",
        body: JSON.stringify({ name: value }),
      });
    } else {
      await api("/api/library/rename-label", {
        method: "POST",
        body: JSON.stringify({ old_label: oldName, new_label: value }),
      });
    }
    state.groupRename = null;
    await loadLibrary();
    toast(kind === "book"
      ? `地址库已改名为「${value}」。`
      : `标签组已改名为「${value}」，整组地址一起更新。`);
  } catch (error) {
    toast(`改名失败：${error.message}`, true);
    button.disabled = false;
  }
}

function updateUndoButton() {
  const button = $("#undo-last-import");
  if (!button) return;
  const item = state.lastImport;
  button.disabled = !item;
  button.title = item
    ? `撤回：${item.summary}（删除新导入 ${item.inserted} 条，还原 ${item.updated} 条）`
    : "没有可撤回的批量导入记录";
}

async function undoLastImport(button) {
  button.disabled = true;
  let finished = false;
  try {
    const info = await api("/api/library/last-import");
    const item = info.item;
    if (!item) { toast("没有可撤回的批量导入记录。", true); return; }
    const parts = [`「${item.summary}」`];
    if (item.inserted) parts.push(`删除新导入 ${item.inserted} 条`);
    if (item.updated) parts.push(`还原被改写 ${item.updated} 条`);
    const createdBooks = (item.books && item.books.length ? item.books : (item.book ? [item.book] : []));
    if (createdBooks.length) parts.push(`移除地址库「${createdBooks.join("、")}」`);
    if (!window.confirm(`撤回上一次导入 ${parts.join("，")}？\n\n撤回只做一次，删除的地址无法恢复。`)) return;
    const result = await api("/api/library/undo-last-import", { method: "POST" });
    await loadLibrary();
    finished = true;
    toast(`已撤回：删除 ${result.deleted} 条，还原 ${result.restored} 条${result.book_removed ? `，并移除地址库「${createdBooks.join("、")}」` : ""}。`);
  } catch (error) {
    toast(`撤回失败：${error.message}`, true);
  } finally {
    if (!finished) button.disabled = false;
  }
}

function updateSeedButton() {
  const button = $("#reinstall-seed-books");
  if (!button) return;
  button.title = state.seedInfo.groups
    ? `重新导入外发包预置地址库（${state.seedInfo.groups} 组 / ${state.seedInfo.addresses} 个地址）：只补回地址库里缺失的地址，已存在的跳过，不覆盖人工改动。`
    : "外发包里没有预置地址库文件（app/seed_books）";
}

async function reinstallSeedBooks(button) {
  button.disabled = true;
  let finished = false;
  try {
    const info = await api("/api/library/seed-books").catch(() => ({ groups: 0, addresses: 0 }));
    if (!info.groups) { toast("外发包里没有预置地址库文件（app/seed_books）。", true); return; }
    const okay = window.confirm(
      `重新导入外发包预置地址库（${info.groups} 组 / ${info.addresses} 个地址）？\n\n` +
      `· 只补回地址库里缺失的地址，已存在的跳过，不会覆盖你改过的分类 / 标签 / 备注。\n` +
      `· 之前解散过的预置组会被重新建出来。\n` +
      `· 导错了可点「撤回上次导入」撤销。`
    );
    if (!okay) return;
    const result = await api("/api/library/seed-books/reinstall", { method: "POST" });
    if (state.bookFilter) state.bookFilter = "";
    await loadLibrary();
    finished = true;
    button.disabled = false;
    if (!result.inserted) {
      toast("预置地址库已是最新，没有缺失的地址。");
      return;
    }
    const detail = (result.groups || [])
      .filter((group) => group.inserted > 0)
      .map((group) => `${group.name} +${group.inserted}`)
      .join("、");
    toast(`已重新导入 ${result.inserted} 个地址${detail ? `（${detail}）` : ""}${result.created_books?.length ? `，重建地址库 ${result.created_books.join("、")}` : ""}。`);
  } catch (error) {
    toast(`重新导入失败：${error.message}`, true);
  } finally {
    if (!finished) button.disabled = false;
  }
}

async function tidyLibrary(button) {
  button.disabled = true;
  try {
    const preview = await api("/api/library/tidy", {
      method: "POST",
      body: JSON.stringify({ dry_run: true }),
    });
    if (!preview.changed) {
      toast(`地址库已经很干净：扫描了 ${preview.total} 条，没有需要整理的项目。`);
      return;
    }
    const parts = [];
    if (preview.fixes.book) parts.push(`清空 ${preview.fixes.book} 个系统角色地址的用户库归属`);
    if (preview.fixes.categories) parts.push(`规整 ${preview.fixes.categories} 条多分类（孤立 / 重复 / 缺主分类）`);
    if (preview.fixes.category) parts.push(`修正 ${preview.fixes.category} 条主分类`);
    if (preview.fixes.exchange) parts.push(`清掉 ${preview.fixes.exchange} 枚残留交易所标记`);
    const okay = window.confirm(
      `整理地址库：扫描 ${preview.total} 条，将修正 ${preview.changed} 条（${parts.join("，")}）。\n\n` +
        `· 只规整脏数据，绝不删除地址、不改你的标签 / 备注。\n` +
        `· 整理后可点「撤回上次导入」整体还原。`
    );
    if (!okay) return;
    const result = await api("/api/library/tidy", {
      method: "POST",
      body: JSON.stringify({ dry_run: false }),
    });
    await loadLibrary();
    const rp = [];
    if (result.fixes.book) rp.push(`移出用户库 ${result.fixes.book} 个`);
    if (result.fixes.categories) rp.push(`规整多分类 ${result.fixes.categories} 条`);
    if (result.fixes.category) rp.push(`修正主分类 ${result.fixes.category} 条`);
    if (result.fixes.exchange) rp.push(`清标记 ${result.fixes.exchange} 枚`);
    toast(`已整理 ${result.changed} 条地址${rp.length ? `（${rp.join("，")}）` : ""}。`);
  } catch (error) {
    toast(`整理失败：${error.message}`, true);
  } finally {
    button.disabled = false;
  }
}

async function saveGroupCategories(button) {
  const kind = button.dataset.groupKind;
  const name = button.dataset.groupName;
  const selected = [...(button.closest(".group-category-editor")?.querySelectorAll("[data-group-category-choice]:checked") || [])]
    .map((checkbox) => checkbox.value);
  if (!selected.length) { toast("请至少勾选一个分类。", true); return; }
  if (!window.confirm(`把「${name}」这一组的地址分类统一改为「${selected.map(categoryLabel).join("、")}」${selected.length > 1 ? "（这组地址会同时属于这几个分类）" : ""}？\n\n整组一起改，交易所/验证者地址会跳过；改错了可点「撤回上次导入」还原。`)) return;
  button.disabled = true;
  try {
    const result = await api("/api/library/group-categories", {
      method: "POST",
      body: JSON.stringify({
        categories: selected,
        book: kind === "book" ? name : "",
        label: kind === "label" ? name : "",
      }),
    });
    state.groupCategory = null;
    await loadLibrary();
    toast(`「${name}」整组分类已改为 ${selected.map(categoryLabel).join("、")}（${result.updated} 个地址${result.skipped ? `，跳过 ${result.skipped} 个交易所/验证者地址` : ""}）。`);
  } catch (error) {
    toast(`分类保存失败：${error.message}`, true);
    button.disabled = false;
  }
}

// -- 组内手动添加地址 ------------------------------------------------------
function isExchangeGroupLabel(name) {
  return name === "人工确认交易所" || name === "人工否定交易所";
}

async function saveGroupAdd(button) {
  const editor = button.closest(".group-add-editor");
  const textarea = editor?.querySelector("[data-group-add-input]");
  const noteInput = editor?.querySelector("[data-group-add-note]");
  const moveInput = editor?.querySelector("[data-group-add-move]");
  const addresses = String(textarea?.value || "").trim();
  if (!addresses) {
    toast("先填入要添加的地址（每行一个）。", true);
    textarea?.focus();
    return;
  }
  const kind = button.dataset.groupKind;
  const name = button.dataset.groupName;
  const bookName = button.dataset.groupBook || "";
  const category = button.dataset.groupCategory || "";
  const isNamedGroup = button.dataset.groupCanRename === "1";
  const moveExisting = Boolean(moveInput?.checked);
  const payload = {
    addresses,
    note: String(noteInput?.value || "").trim(),
    category,
    move_existing: moveExisting,
  };
  if (bookName) {
    payload.book = bookName;
    payload.label = bookName;
  } else if (kind === "label" && isNamedGroup) {
    payload.label = name;
  }
  button.disabled = true;
  try {
    const result = await api("/api/library/group-addresses", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.groupAdd = null;
    await loadLibrary();
    const parts = [];
    if (result.inserted) parts.push(`已加到「${name}」${result.inserted} 个地址`);
    if (result.moved) parts.push(`从别的组转入 ${result.moved} 个`);
    if (result.invalid_count) {
      const sample = result.invalid.slice(0, 3).join("、");
      parts.push(`${result.invalid_count} 个格式不对（${sample}${result.invalid_count > 3 ? "…" : ""}）`);
    }
    const groups = [...new Set((result.conflicts || []).map((item) => item.group))];
    if (!parts.length && !result.conflict_count) {
      parts.push(`这些地址本来就在「${name}」`);
    }
    if (result.conflict_count) {
      const where = groups.slice(0, 3).join("」「");
      parts.push(
        `${result.conflict_count} 个已在「${where}」组，已跳过——勾选“已在别的组的地址也移到本组”再点一次就能转过来`
      );
    }
    toast(`${parts.join("；")}。`, Boolean(result.conflict_count && !result.inserted && !result.moved));
  } catch (error) {
    toast(`添加失败：${error.message}`, true);
    button.disabled = false;
  }
}

async function decideLibraryExchange(button) {
  button.disabled = true;
  try {
    await api(`/api/library/${button.dataset.rowId}/confirm-exchange`, {
      method: "POST",
      body: JSON.stringify({ decision: button.dataset.libraryExchangeDecision }),
    });
    await loadLibrary();
    const decision = button.dataset.libraryExchangeDecision;
    toast(
      decision === "confirm"
        ? "已确认，扫描时允许过滤该交易所地址。"
        : decision === "reject"
          ? "已否定，该地址不会被交易所过滤；判错可点「改为交易所」。"
          : "已重置为待确认，可重新判断。",
      false
    );
  } catch (error) {
    toast(`交易所人工结论更新失败：${error.message}`, true);
    button.disabled = false;
  }
}

function selectedLibraryAddresses() {
  const ids = new Set(state.librarySelection);
  return (state.library || [])
    .filter((row) => ids.has(String(row.id)))
    .map((row) => row.address);
}

async function exportLibrary(scope = "all") {
  const formatEl = $("#library-export-format");
  const format = formatEl ? formatEl.value : "csv";
  const addresses = scope === "selected" ? selectedLibraryAddresses() : [];
  if (scope === "selected" && !addresses.length) {
    toast("没有勾选任何地址。先勾选要导出的地址，或点「导出全部」。", true);
    return;
  }
  try {
    const response = scope === "selected"
      ? await fetch("/api/library/export", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ format, addresses }),
        })
      : await fetch(`/api/library/export?format=${encodeURIComponent(format)}`);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || `导出失败 (${response.status})`);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    const suffix = scope === "selected" ? `-selected-${addresses.length}` : "";
    link.download = `bittensor-address-library${suffix}-${new Date().toISOString().slice(0, 10)}.${format}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    toast(
      scope === "selected"
        ? `已导出选中的 ${addresses.length} 个地址（${format.toUpperCase()}）。`
        : `地址库全部地址已导出为 ${format.toUpperCase()}，可在其他设备通过“导入文件”恢复。`
    );
  } catch (error) {
    toast(`地址库导出失败：${error.message}`, true);
  }
}

async function saveRelationNote(button) {
  const rowElement = button.closest("tr");
  const address = rowElement?.dataset.relatedAddress;
  const input = rowElement?.querySelector("[data-relation-note-input]");
  if (!address || !input) return;
  button.disabled = true;
  try {
    const result = await api("/api/notes", {
      method: "POST",
      body: JSON.stringify({ address, note: input.value }),
    });
    const row = state.lastResult?.related?.find((entry) => entry.address === address);
    if (row) {
      row.library_note = input.value;
      if (result.item) {
        row.match = true;
        row.library_category = result.item.category;
        row.library_label = result.item.label;
        row.library_source = result.item.source;
      }
    }
    button.textContent = "已保存";
    window.setTimeout(() => { button.textContent = "保存备注"; }, 1400);
  } catch (error) { toast(`备注保存失败：${error.message}`, true); }
  finally { button.disabled = false; }
}

async function copyAddress(address, button) {
  if (!address) return;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(address);
    } else {
      const input = document.createElement("textarea");
      input.value = address;
      input.setAttribute("readonly", "");
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      if (!document.execCommand("copy")) throw new Error("clipboard unavailable");
      input.remove();
    }
    const original = button.textContent;
    button.textContent = "已复制";
    window.setTimeout(() => { button.textContent = original || "复制"; }, 1200);
  } catch (_) {
    toast("浏览器未允许自动复制，请手动选择地址复制。", true);
  }
}

/* 本地重算关联图（不调 API）。
   ------------------------------------------------------------------------
   「刷新结果」以前是重新跑一遍 API：慢、还烧额度。但它的目的是"把已移除
   的地址、以及只经由它们连通的线索剔掉"，这件事用结果里已有的 edges 就能
   算——不需要再问一次链上数据。

   做法：从起始地址做 BFS，只沿 edges 走，且
     · 碰到已移除的地址 → 不进入、也不向下扩展；
     · 碰到关联终点（交易所 / 验证者 / 公共地址）→ 计入结果但不再向下扩展；
   其余地址按"从起始地址是否可达"保留，层级按 BFS 深度重算。

   返回被剔掉的地址数，调用方提示用户。注意这是**本地剪枝**，不会补出新
   地址；想看最新的链上情况仍要点「扫描关联」。 */
/* 按「过滤交易所 / 验证者 / 公共地址」勾选，立即在本地隐藏或恢复。
   ------------------------------------------------------------------------
   以前这四个勾选框**只在发起查询时被读取**，没有绑定任何 change 事件——
   勾上之后界面毫无变化，必须重新点「扫描关联」才生效。用户看到的就是
   "勾了过滤但没隐藏"。

   过滤本质上是显示开关：地址库里已经有身份信息（EXCHANGE/VALIDATOR/PUBLIC
   分类），据此就能立刻判断哪些该隐藏，不需要再问一次 API。所以这里做本地
   过滤，并把被隐藏的行存进 state.filteredOut，取消勾选时原样放回。

   注意：交易所只过滤**已人工确认**的（与查询口径一致）；"疑似交易所（待确认）"
   会保留，否则会把只是像交易所的正常地址一起吞掉。 */
function applyLocalFilters() {
  const data = state.lastResult;
  if (!data) return { hidden: 0, shown: 0 };
  const wantExchange = Boolean($("#filter-exchanges")?.checked);
  const wantValidator = Boolean($("#filter-validators")?.checked);
  const wantPublic = Boolean($("#filter-publics")?.checked);

  const namesOf = (row) =>
    [row.library_category, ...(row.library_categories || [])]
      .map((value) => String(value || "").toUpperCase());

  const shouldHide = (row) => {
    const names = namesOf(row);
    if (wantPublic && names.includes("PUBLIC")) return true;
    if (wantValidator && names.includes("VALIDATOR")) return true;
    if (wantExchange && names.includes("EXCHANGE") && row.exchange_confirmed && !row.exchange_rejected) {
      return true;
    }
    return false;
  };

  // 先恢复：之前被隐藏、但现在不该隐藏的，放回去。
  let shown = 0;
  const restored = [];
  for (const [address, row] of state.filteredOut) {
    const nowHide = shouldHide(row);
    if (!nowHide) { restored.push(row); state.filteredOut.delete(address); shown += 1; }
  }
  if (restored.length) {
    data.related = [...data.related, ...restored];
  }

  // 再隐藏：当前该隐藏、但还在结果里的。
  let hidden = 0;
  const kept = [];
  for (const row of data.related) {
    if (shouldHide(row) && !state.removedAddresses.has(row.address)) {
      state.filteredOut.set(row.address, row);
      hidden += 1;
      continue;
    }
    kept.push(row);
  }
  data.related = kept;
  return { hidden, shown };
}

/* 本地版「关联终点」判定，与后端 relation.terminal_roles() 同一口径。
   ------------------------------------------------------------------------
   为什么要在前端也做一份：用户要求「只要标记上，历史查询记录、刷新仍然要能
   自动校正」。刷新结果现在是纯本地重算（不调 API），如果只看当前结果行里的
   身份，就认不出"刚在别处标成公共地址、这一行还没刷新过"的地址；而地址库
   全量在 state.library 里，够用来算。

   口径必须和后端一致，否则"后端剪掉了、前端刷新又放回来"会来回打架：
     · EXCHANGE 分类且已人工确认（人工否定的不算）
     · VALIDATOR / PUBLIC 分类
     · 标签或备注里写明角色；带「否定 / 不是 / 取消」的不算
   注意：隧道访问时前端状态可能是旧的，所以这里只是"本地能算多少算多少"，
   最终以标记后后端返回的 correction 为准。 */
function localTerminalRoles() {
  const roles = new Map();
  const add = (address, name) => {
    if (!address) return;
    if (!roles.has(address)) roles.set(address, new Set());
    roles.get(address).add(name);
  };
  for (const row of state.library || []) {
    const names = [row.category, ...(row.categories || [])]
      .map((value) => String(value || "").toUpperCase())
      .filter(Boolean);
    const blob = `${row.label || ""} ${row.note || ""}`;
    const negated = ["否定", "不是", "取消"].some((word) => blob.includes(word));
    const hit = new Set();
    if (names.includes("EXCHANGE") && row.exchange_confirmed && !row.exchange_rejected) {
      hit.add("EXCHANGE");
    }
    if (names.includes("VALIDATOR")) hit.add("VALIDATOR");
    if (names.includes("PUBLIC")) hit.add("PUBLIC");
    if (!hit.size && !row.exchange_rejected && !negated && blob.includes("交易所")) {
      hit.add("EXCHANGE");
    }
    if (!hit.has("PUBLIC") && !negated && blob.includes("公共地址")) hit.add("PUBLIC");
    if (!hit.has("VALIDATOR") && !negated && blob.includes("验证者")) hit.add("VALIDATOR");
    if (names.includes("系统") || names.includes("SYSTEM")) hit.add("SYSTEM");
    for (const name of hit) add(row.address, name);
  }
  return roles;
}

/* 这一行是不是「穿过终点才连上的」。
   ------------------------------------------------------------------------
   后端 prune_archive_payload 的判据是 path[:-1] 里出现终点就剔掉。前端按
   同一条路径（row.path_transfers）判断，才能保证刷新与后端结果一致。
   终点自己也出现在结果里（它是一级/二级邻居），所以判断时要把它自己排除，
   否则会把终点本行也删掉。 */
function passesThroughTerminal(row, terminals, seed) {
  const hops = row.path_transfers || [];
  if (!hops.length) return false;
  const chain = [];
  for (const hop of hops) {
    const from = hop.path_from || hop.from_address;
    const to = hop.path_to || hop.to_address;
    if (from) chain.push(from);
    if (to) chain.push(to);
  }
  return chain.some(
    (address) => address && address !== row.address && address !== seed && terminals.has(address),
  );
}

function rebuildRelationsLocally() {
  const data = state.lastResult;
  if (!data) return { pruned: 0, kept: 0 };
  const edges = data.edges || [];
  if (!edges.length) {
    // 没有 edges 就没法在本地判断连通性，只能按"直接移除列表"过滤。
    const kept = (data.related || []).filter(
      (row) => !state.removedAddresses.has(row.address)
    );
    return { pruned: (data.related || []).length - kept.length, kept: kept.length };
  }

  const seed = String(data.seed || "").trim();
  // 邻接表：无向（转出/转入都算资金往来），与关联挖掘的口径一致。
  const adjacency = new Map();
  const link = (a, b) => {
    if (!a || !b || a === b) return;
    if (!adjacency.has(a)) adjacency.set(a, new Set());
    if (!adjacency.has(b)) adjacency.set(b, new Set());
    adjacency.get(a).add(b);
    adjacency.get(b).add(a);
  };
  edges.forEach((edge) => link(edge.from_address, edge.to_address));

  const relatedByAddress = new Map(
    (data.related || []).map((row) => [row.address, row])
  );
  // 关联终点：按地址库里的身份判断（与扫描时的截止规则一致）。
  const isTerminal = (address) => {
    const row = relatedByAddress.get(address);
    if (!row) return false;
    const names = [row.library_category, ...(row.library_categories || [])]
      .map((value) => String(value || "").toUpperCase());
    if (names.includes("PUBLIC") || names.includes("VALIDATOR")) return true;
    return names.includes("EXCHANGE") && Boolean(row.exchange_confirmed);
  };

  // BFS：深度从起始地址算起，起点深度 0。
  //
  // 关键区分：**「终点不向下扩展」是查询时的规则，不是刷新时的删除依据。**
  // 终点地址（交易所/验证者/公共地址）自己会出现在结果里，而它在 result
  // 里的"下游"是上一轮查询时就已经截断过的——刷新时如果严格只保留
  // "从起点可达且不被终点阻断"的地址，就会把它们误删。所以这里分两轮：
  //   1) reachable：只把"移除的地址"当墙，算出哪些地址仍与起点连通；
  //   2) depth：再按终点规则算层级，仅用于重新标 depth（不影响保留与否）。
  // 关键：**移除一个地址不等于切断所有经过它的路径。**
  // 图是无向的，E 被移除后 F 仍能经 G 绕到起点——如果简单把"移除的地址"
  // 当墙，F、G 会一起消失，等于误删。正确判据是可达性：
  // 从起点出发、**只把被移除的地址排除在路径之外**，仍能走到的地址都保留。
  // 只有"所有路径都必须经过被移除地址"的地址才会真正变得不可达。
  const reachable = new Set();
  if (seed) {
    reachable.add(seed);
    const queue = [seed];
    // 起点自身若被移除，仍从它出发（整图不可信的情况交给调用方处理）。
    while (queue.length) {
      const current = queue.shift();
      for (const next of adjacency.get(current) || []) {
        if (reachable.has(next)) continue;
        if (state.removedAddresses.has(next)) continue; // 不移入，自然也就不会从它继续
        reachable.add(next);
        queue.push(next);
      }
    }
  }

  // 层级：沿同一条 BFS，但遇到终点就停止扩展（与查询规则一致）。
  const depthOf = new Map();
  if (seed) depthOf.set(seed, 0);
  const depthQueue = seed ? [seed] : [];
  while (depthQueue.length) {
    const current = depthQueue.shift();
    const depth = depthOf.get(current) || 0;
    if (current !== seed && state.removedAddresses.has(current)) continue;
    if (current !== seed && isTerminal(current)) continue; // 终点不向下扩展
    for (const next of adjacency.get(current) || []) {
      if (depthOf.has(next)) continue;
      if (state.removedAddresses.has(next)) continue;
      depthOf.set(next, depth + 1);
      depthQueue.push(next);
    }
  }

  const terminals = localTerminalRoles();
  let pruned = 0;
  let prunedByRole = 0;
  const keptRows = [];
  for (const row of data.related || []) {
    if (state.removedAddresses.has(row.address)) { pruned += 1; continue; }
    // 不可达 = 只经由被移除的地址连通，剔掉。
    if (seed && !reachable.has(row.address)) { pruned += 1; continue; }
    // 路径穿过交易所/验证者/公共地址：这条线索是"顺着该终点往下挖"挖出来的，
    // 与后端口径一致剔掉。标记之后刷新即可生效，不用重新扫描。
    if (passesThroughTerminal(row, terminals, seed)) { pruned += 1; prunedByRole += 1; continue; }
    // 层级优先用重算值；被终点截断而算不出的，沿用它原来的层级。
    const depth = depthOf.has(row.address) ? depthOf.get(row.address) : row.depth;
    keptRows.push({ ...row, depth: Math.max(1, Number(depth) || 1) });
  }

  // 只替换 related；edges 保持原样（下游仍可用于路径明细）。
  state.lastResult = { ...data, related: keptRows };
  state.exchangePruned.clear();
  return { pruned, prunedByRole, kept: keptRows.length };
}

function pruneDownstreamOf(address) {
  // 只把「路径经过该地址」的关联地址在本次会话里隐藏：真正是否移除由刷新后的
  // 后端终点规则决定（还有别的通路的地址刷新后仍会出现，避免误删）。
  const rows = state.lastResult?.related || [];
  let count = 0;
  rows.forEach((row) => {
    if (row.address === address) return;
    const hops = row.path_transfers || [];
    const onPath = hops.some((hop) => (
      hop.path_from === address
      || hop.path_to === address
      || hop.from_address === address
      || hop.to_address === address
    ));
    if (!onPath) return;
    if (!state.exchangePruned.has(row.address)) {
      state.exchangePruned.add(row.address);
      count += 1;
    }
  });
  return count;
}

// 系统角色互斥的确认框。
//
// 用户要求：「公共地址和交易所地址互斥，以最后操作为准，要有弹窗提示该地址
// 要从原来的库移出、并移入后面确认的库。」
//
// 这里在**发请求前**先看该地址当前是什么身份：如果已经是另一种系统角色，
// 就把"将从 X 分组移到 Y 分组"写清楚让用户确认；没有冲突就不打扰。
const ROLE_CONFLICT_LABEL = {
  PUBLIC: "公共地址",
  EXCHANGE: "交易所",
  VALIDATOR: "验证者",
};

function currentRolesOf(address) {
  const row = (state.lastResult?.related || []).find((entry) => entry.address === address);
  const names = [];
  if (row) {
    for (const name of row.library_categories || []) names.push(String(name).toUpperCase());
    if (row.library_category) names.push(String(row.library_category).toUpperCase());
  }
  // 地址库清单里的记录（没有扫描结果时）
  const libRow = (state.library || []).find((entry) => entry.address === address);
  if (libRow) {
    for (const name of libRow.categories || []) names.push(String(name).toUpperCase());
    if (libRow.category) names.push(String(libRow.category).toUpperCase());
  }
  return new Set(names);
}

function confirmRoleSwitch(address, targetRole) {
  const roles = currentRolesOf(address);
  const conflicts = ["PUBLIC", "EXCHANGE", "VALIDATOR"].filter(
    (name) => name !== targetRole && roles.has(name),
  );
  if (!conflicts.length) return true;
  const from = conflicts.map((name) => ROLE_CONFLICT_LABEL[name]).join("、");
  const to = ROLE_CONFLICT_LABEL[targetRole];
  return window.confirm(
    `这个地址已被标为「${from}」。\n\n` +
      `系统角色是互斥的，确认后将以本次操作为准：\n` +
      `· 从「${from}」分组移出\n` +
      `· 移入「${to}」分组\n\n` +
      `地址：${address}\n\n确定要改为「${to}」吗？`,
  );
}

// 后端回报「这条路以前是别的角色」时补一句。
//
// 远程经隧道访问时本地状态可能还是旧的（用户说的"主机那边还没改过来"），
// 此时前端压根看不出冲突、也就不会弹确认框；真正的切换结果由后端返回，
// 这里据实告知，不能默默把地址从一个分组挪到另一个分组。
function switchedText(result) {
  const from = result?.switched_from || [];
  if (!from.length) return "";
  return `（已从「${from.join("、")}」分组移出）`;
}

async function decideExchange(address, decision, button) {
  if (!address) return;
  // 确认交易所 = 切换系统身份，可能与现有的公共地址/验证者冲突。
  if (decision === "confirm" && !confirmRoleSwitch(address, "EXCHANGE")) return;
  button.disabled = true;
  try {
    const result = await api("/api/library/confirm-exchange-address", {
      method: "POST",
      body: JSON.stringify({ address, label: "", decision }),
    });
    const item = result.item;
    const row = state.lastResult?.related?.find((entry) => entry.address === address);
    if (row && item) {
      row.match = true;
      row.library_label = item.label;
      row.library_category = item.category;
      row.library_note = item.note;
      row.library_source = item.source;
      row.exchange_confirmed = item.exchange_confirmed;
      row.exchange_rejected = item.exchange_rejected;
      if (decision === "confirm") {
        row.address_role = item.label || "交易所地址";
        row.role_reason = "已由用户人工确认并加入交易所过滤库。";
      } else if (decision === "reject") {
        row.address_role = "已人工否定交易所";
        row.role_reason = "已由用户人工否定，不会进入交易所过滤集合。";
      } else {
        row.address_role = "疑似交易所（待确认）";
        row.role_reason = "交易所候选尚未人工确认，交易所过滤不可用。";
      }
    }
    const pruned = decision === "confirm" ? pruneDownstreamOf(address) : 0;
    renderResult(state.lastResult);
    if (decision === "confirm") {
      const corrected = correctionText(result.correction);
      toast((pruned
        ? `已标为交易所：其下游 ${pruned} 个关联地址已从列表隐藏，点「刷新结果」重查后不会再出现。`
        : "已标为交易所：该地址作为关联终点，刷新后不再向下扩展。") + switchedText(result) + corrected, false);
    } else if (decision === "reject") {
      toast("已人工否定该地址；后续扫描不会再将其列为交易所候选。判错可点「改为交易所」。", false);
    } else {
      toast("已重置为待确认：该地址回到“疑似交易所（待确认）”，可重新判断。", false);
    }
  } catch (error) {
    toast(`确认失败：${error.message}`, true);
    button.disabled = false;
  }
}

async function decidePublic(address, decision, button) {
  if (!address) return;
  const marking = decision === "mark";
  if (marking && !confirmRoleSwitch(address, "PUBLIC")) return;
  button.disabled = true;
  const marked = decision === "mark";
  try {
    const result = await api("/api/library/mark-public", {
      method: "POST",
      body: JSON.stringify({ address, marked }),
    });
    const item = result.item;
    const row = state.lastResult?.related?.find((entry) => entry.address === address);
    if (row && item) {
      row.match = true;
      row.library_label = item.label;
      row.library_category = item.category;
      row.library_categories = item.categories || [];
      row.library_note = item.note;
      row.library_source = item.source;
      row.address_role = marked ? "公共地址" : "";
      row.role_reason = marked
        ? "地址库人工标记为公共地址：此类地址会和大量不确定钱包往来，查到即作为关联终点不再向下扩展。"
        : "";
    }
    // 和「标为交易所」一致：本会话先把只经由它连通的下游在列表里隐藏，
    // 真正是否移除以刷新后重查的结果为准。
    const pruned = marked ? pruneDownstreamOf(address) : 0;
    // 只在结果页已经打开时重绘，避免在地址库页点按钮被跳回结果页。
    const resultPanel = $("#result");
    if (row && resultPanel && !resultPanel.classList.contains("hidden")) {
      renderResult(state.lastResult);
    }
    await loadLibrary();
    if (marked) {
      const corrected = correctionText(result.correction);
      toast((pruned
        ? `已标为公共地址：其下游 ${pruned} 个关联地址已从列表隐藏，点「刷新结果」重查后不会再展开。`
        : "已标为公共地址：该地址作为关联终点，刷新后不再向下扩展。") + switchedText(result) + corrected, false);
    } else {
      toast("已取消公共地址标记（原有分类保持不变）。", false);
    }
  } catch (error) {
    toast(`公共地址标记失败：${error.message}`, true);
    button.disabled = false;
  }
}

async function decideValidator(address, decision, button) {
  if (!address) return;
  const marking = decision === "mark";
  if (marking && !confirmRoleSwitch(address, "VALIDATOR")) return;
  button.disabled = true;
  const marked = decision === "mark";
  try {
    const result = await api("/api/library/mark-validator", {
      method: "POST",
      body: JSON.stringify({ address, marked }),
    });
    const item = result.item;
    const row = state.lastResult?.related?.find((entry) => entry.address === address);
    if (row && item) {
      row.match = true;
      row.library_label = item.label;
      row.library_category = item.category;
      row.library_categories = item.categories || [];
      row.library_note = item.note;
      row.library_source = item.source;
      row.address_role = marked ? "验证者" : "";
      row.role_reason = marked
        ? "地址库人工标记为验证者：查到即作为关联终点，不再向下扩展。"
        : "";
    }
    const pruned = marked ? pruneDownstreamOf(address) : 0;
    const resultPanel = $("#result");
    if (row && resultPanel && !resultPanel.classList.contains("hidden")) {
      renderResult(state.lastResult);
    }
    await loadLibrary();
    if (marked) {
      const corrected = correctionText(result.correction);
      toast((pruned
        ? `已标为验证者：其下游 ${pruned} 个关联地址已从列表隐藏，点「刷新结果」重查后不会再展开。`
        : "已标为验证者：该地址作为关联终点，刷新后不再向下扩展。") + switchedText(result) + corrected, false);
    } else {
      toast("已取消验证者标记（原有分类保持不变）。", false);
    }
  } catch (error) {
    toast(`验证者标记失败：${error.message}`, true);
    button.disabled = false;
  }
}

async function addAddress() {
  const address = $("#lib-address").value.trim();
  if (!address) { toast("请输入地址。", true); return; }
  try {
    await api("/api/library", { method: "POST", body: JSON.stringify({ address, label: $("#lib-label").value.trim(), category: $("#lib-category").value, note: $("#lib-note").value.trim() }) });
    $("#lib-address").value = "";
    $("#lib-label").value = "";
    $("#lib-note").value = "";
    await loadLibrary();
    toast("地址已加入已知地址库。");
  } catch (error) { toast(error.message, true); }
}

/* -- 导入地址库：先弹窗问清楚「导到哪个库」---------------------------------
   用户原话：「应该要弹窗让我确认导入到哪个地址库或者新增地址库，填写地址库
   名称和分类，如果是导入已有地址库，还有去重，只导入新增部分。」

   以前点「导入文件」是直接 POST 到 /api/library/import，地址全落到默认分类、
   库名为空——用户回头找不到这批地址，还得一条条改。现在流程是：
   选文件 → 弹窗（预检 + 选库/新建 + 分类 + 库备注）→ 确认才真正导入。 */

let pendingImportFile = null;   // 已选好、等确认的文件
let importBooks = [];           // 可选的自建库清单

function openImportDialog(file) {
  pendingImportFile = file;
  $("#import-dialog-file").textContent = `${file.name} · ${formatBytes(file.size)}`;
  $("#import-dialog").classList.remove("hidden");
  // 默认「新建地址库」，库里没有可选项时也只能新建。
  const hasBooks = importBooks.length > 0;
  $("#import-mode-new").checked = true;
  syncImportModeUI();
  $("#import-book-name").value = suggestBookName(file.name);
  $("#import-book-note").value = "";
  $("#import-preview").innerHTML = '<span class="import-preview-loading">正在检查文件…</span>';
  $("#import-dedup-hint").textContent = "";
  $("#import-confirm").disabled = true;
  // 弹窗打开时先把库清单刷新一遍，避免刚建的库不在下拉里。
  void refreshImportBooks();
  void runImportPreview();
  setTimeout(() => $("#import-book-name").focus(), 40);
}

function closeImportDialog() {
  $("#import-dialog").classList.add("hidden");
  pendingImportFile = null;
  $("#library-file").value = "";
}

function formatBytes(size) {
  const n = Number(size) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/* 用文件名猜一个库名，省得每次都手打。去掉扩展名和常见前缀噪音。 */
function suggestBookName(filename) {
  const base = String(filename || "").replace(/\.[^.]+$/, "").trim();
  if (!base || base.length > 60) return "";
  return base;
}

async function refreshImportBooks() {
  try {
    const data = await api("/api/library/books");
    importBooks = Array.isArray(data.items) ? data.items : [];
  } catch {
    importBooks = [];
  }
  const select = $("#import-book-select");
  select.innerHTML = importBooks.length
    ? importBooks.map((item) => `<option value="${esc(item.name)}">${esc(item.name)}（${item.count} 个）</option>`).join("")
    : '<option value="">（还没有自建地址库）</option>';
  // 没有库可选时，禁用「已有地址库」这一项，免得选了却导不进去。
  $("#import-mode-existing").disabled = !importBooks.length;
  if (!importBooks.length) {
    $("#import-mode-new").checked = true;
    syncImportModeUI();
  }
}

function syncImportModeUI() {
  const useNew = $("#import-mode-new").checked;
  $("#import-new-field").classList.toggle("hidden", !useNew);
  $("#import-existing-field").classList.toggle("hidden", useNew);
}

function currentImportBook() {
  return $("#import-mode-new").checked
    ? $("#import-book-name").value.trim()
    : $("#import-book-select").value;
}

/* 预检：只解析不入库，告诉用户这份文件有多少条、多少条已在目标库里。 */
async function runImportPreview() {
  if (!pendingImportFile) return;
  const form = new FormData();
  form.append("file", pendingImportFile);
  const book = currentImportBook();
  const url = `/api/library/import/preview${book ? `?book=${encodeURIComponent(book)}` : ""}`;
  const box = $("#import-preview");
  box.innerHTML = '<span class="import-preview-loading">正在检查文件…</span>';
  $("#import-confirm").disabled = true;
  try {
    const response = await fetch(url, { method: "POST", body: form });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "无法解析这个文件");
    renderImportPreview(data);
    $("#import-confirm").disabled = data.valid <= 0;
  } catch (error) {
    box.innerHTML = `<span class="bad">${esc(error.message)}</span>`;
    $("#import-confirm").disabled = true;
  }
}

function renderImportPreview(data) {
  const bits = [`共认出 <b>${data.total_found ?? data.valid}</b> 个地址片段`];
  bits.push(`有效 <b>${data.valid}</b> 条`);
  if (data.duplicate) bits.push(`文件内重复 <b>${data.duplicate}</b> 条已合并`);
  if (data.remarks) bits.push(`识别备注 <b>${data.remarks}</b> 条`);
  let html = `<div>${bits.join(" · ")}</div>`;

  if (data.invalid) {
    const samples = (data.invalid_samples || []).slice(0, 3).join("、");
    html += `<div class="bad">${data.invalid} 个格式不正确，将跳过${samples ? `（如 ${esc(samples)}）` : ""}。</div>`;
  }
  if ((data.suspect_remarks || []).length) {
    html += `<div class="warn">备注 ${esc(data.suspect_remarks.join("、"))} 看着像粘贴残留，导入后可核对。</div>`;
  }
  $("#import-preview").innerHTML = html;

  // 去重提示：这是用户最关心的一句——「只导入新增部分」到底会加几条。
  const hint = $("#import-dedup-hint");
  const book = currentImportBook();
  if (!book) {
    hint.innerHTML = "填一个地址库名称，这批地址就会归到该库下，方便日后按库查看。";
    return;
  }
  const fresh = Math.max(0, data.valid - (data.already_in_book || 0));
  if (data.already_in_book) {
    hint.innerHTML =
      `「${esc(book)}」里已有 <span class="num">${data.already_in_book}</span> 条，` +
      `本次只导入新增的 <span class="num">${fresh}</span> 条，重复的会跳过。`;
  } else if (fresh === 0) {
    hint.innerHTML = `这份清单里的地址都已在「${esc(book)}」中，导入不会新增任何条目。`;
  } else {
    // 不说「库是空的」：库里可能有几百条、只是跟这份清单没交集。
    hint.innerHTML = `这份清单有 <span class="num">${fresh}</span> 条不在「${esc(book)}」里，将全部导入。`;
  }
  if (data.in_other_books) {
    hint.innerHTML += ` 其中 <span class="num">${data.in_other_books}</span> 条已在其他库里，会保留原库归属，只补本库标记。`;
  }
}

async function confirmImport() {
  if (!pendingImportFile) return;
  const useNew = $("#import-mode-new").checked;
  const book = currentImportBook();
  const category = $("#import-category").value;
  const note = $("#import-book-note").value.trim();

  if (!book) {
    toast(useNew ? "请填写地址库名称。" : "请选择一个地址库。", true);
    return;
  }
  if (useNew && importBooks.some((item) => item.name === book)) {
    toast(`已有同名地址库「${book}」，请换一个名字，或改用「已有地址库」。`, true);
    return;
  }

  const button = $("#import-confirm");
  button.disabled = true;
  button.textContent = "导入中…";
  const form = new FormData();
  form.append("file", pendingImportFile);
  const params = new URLSearchParams({
    filename: pendingImportFile.name,
    book,
  });
  if (category) params.set("category", category);
  if (note) params.set("note", note);

  try {
    const response = await fetch(`/api/library/import?${params}`, { method: "POST", body: form });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "导入失败");
    await loadLibrary();
    await refreshImportBooks();
    closeImportDialog();
    toast(describeImportResult(data), Boolean(data.invalid));
  } catch (error) {
    toast(error.message, true);
    button.disabled = false;
    button.textContent = "开始导入";
  }
}

/* 导入结果回显：把「自动修正了什么」讲清楚，并点明归到了哪个库。
   用户导进来的常是手抄/复制拼接的清单，出现重复和格式问题是常态，
   所以这里要如实报数，而不是只给一句「导入完成」。 */
function describeImportResult(data) {
  const parts = [`新增 ${data.inserted ?? 0}`];
  if (data.updated) parts.push(`更新 ${data.updated}`);
  if (data.already_in_book) parts.push(`库内已存在跳过 ${data.already_in_book}`);
  else if (data.skipped) parts.push(`无变化 ${data.skipped}`);
  if (data.duplicate) parts.push(`文件内去重 ${data.duplicate}`);
  if (data.remarks) parts.push(`保留备注 ${data.remarks}`);
  const where = data.book ? `「${data.book}」` : "";
  let text = `已导入${where}：${parts.join("，")}。`;
  if (data.invalid) {
    const samples = (data.invalid_samples || []).join("、");
    text += ` 有 ${data.invalid} 个格式不正确未导入${samples ? `（如 ${samples}）` : ""}。`;
  }
  if ((data.suspect_remarks || []).length) {
    text += ` 备注 ${data.suspect_remarks.join("、")} 看着像粘贴残留，建议核对。`;
  }
  return text;
}

// 把「新增了哪些官方交易所地址」拼成人能读的一行：名称（地址后四位）。
function describeExchangeAddresses(items, limit = 6) {
  const list = (items || []).filter((item) => item && item.address);
  const shown = list.slice(0, limit).map((item) => {
    const name = String(item.label || "").trim() || "未命名";
    return `${name}（${shortAddr(item.address)}）`;
  });
  const rest = list.length - shown.length;
  return `${shown.join("、")}${rest > 0 ? ` 等 ${list.length} 个` : ""}`;
}

async function syncExchangeLibrary() {
  const button = $("#sync-exchanges");
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const data = await api("/api/library/import-exchanges", { method: "POST" });
    await loadLibrary();
    await refreshExchangeSyncStatus();
    const added = data.inserted_addresses || [];
    const locked = data.locked_addresses || [];
    const cacheText = data.from_cache ? "（使用 5 分钟内缓存）" : "";
    const parts = [];
    if (added.length) parts.push(`新增 ${added.length} 个：${describeExchangeAddresses(added)}`);
    if (locked.length) parts.push(`另有 ${locked.length} 个已有地址补上了官方交易所标记`);
    if (!added.length && !locked.length) parts.push("没有新增官方交易所地址，名单已是最新");
    const corrected = added.length || locked.length ? await autoCorrectAfterSync() : "";
    toast(
      `官方交易所同步完成：${parts.join("；")}。名单共 ${data.official_total ?? 0} 个${cacheText}。` +
        corrected
    );
    if (added.length || locked.length) await api("/api/library/exchange-sync/ack", { method: "POST" });
  } catch (error) {
    toast(`交易所地址同步失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "同步官方交易所地址";
  }
}

// 人工确认交易所/验证者/公共地址后，后端会把历史结果里它的下游关联剪掉，
// 各接口把这个校正结果放在 correction 字段里返回。
function correctionText(correction) {
  const archives = correction && correction.archives;
  if (!archives || !archives.changed) return "";
  return `；已顺带校正 ${archives.changed} 条历史结果（移除 ${archives.related_removed} 条无效关联）`;
}

// 同步名单会一次新增大量关联终点，同步完顺手校正一遍，用户不用再点。
async function autoCorrectAfterSync() {
  try {
    const report = await api("/api/library/reconcile", {
      method: "POST",
      body: JSON.stringify({ dry_run: false }),
    });
    return correctionText(report);
  } catch (_error) {
    return "";
  }
}

async function reconcileHistory() {
  const button = $("#reconcile-history");
  if (!button) return;
  const label = button.textContent;
  button.disabled = true;
  try {
    button.textContent = "检查中…";
    const preview = await api("/api/library/reconcile", {
      method: "POST",
      body: JSON.stringify({ dry_run: true }),
    });
    const archives = preview.archives || {};
    if (!archives.changed) {
      toast(
        `历史结果已经是干净的：${archives.scanned} 条记录里没有交易所/验证者/公共地址下游的无效关联。`
      );
      return;
    }
    const roles = (preview.terminal && preview.terminal.by_role) || {};
    const roleText = Object.entries(roles)
      .map(([name, count]) => `${name} ${count}`)
      .join("、");
    const watch = preview.watch || {};
    const okay = window.confirm(
      `将按当前地址库校正 ${archives.changed} 条历史查询结果：\n\n` +
        `· ${archives.related_changed ?? archives.changed} 条记录的关联被清理：共移除 ${archives.related_removed} 条无效关联（交易所/验证者/公共地址的下游）\n` +
        `· 自动入库候选清理 ${watch.candidates_removed ?? 0} 条、自动入库撤回 ${watch.auto_imports_revoked ?? 0} 条\n\n` +
        (archives.unverified
          ? `\n另有 ${archives.unverified} 条关联缺少逐跳路径、无法确认是不是终点下游，已按「不删」处理，建议重查一次。\n`
          : "") +
        `当前关联终点：${roleText || "无"}。\n` +
        `地址库本身不会被修改；校正后历史页的「关联数」会变小，重新导出也是校正后的结果。`
    );
    if (!okay) return;
    button.textContent = "校正中…";
    const report = await api("/api/library/reconcile", {
      method: "POST",
      body: JSON.stringify({ dry_run: false }),
    });
    const done = report.archives || {};
    const cleaned = report.watch || {};
    await loadLibrary();
    if (typeof loadHistory === "function") {
      try {
        await loadHistory(0);
      } catch (_error) {
        /* 历史面板没打开时忽略 */
      }
    }
    toast(
      `已校正 ${done.changed} 条历史结果：移除 ${done.related_removed} 条由交易所/验证者/公共地址产生的无效关联；` +
        `自动入库候选清理 ${cleaned.candidates_removed} 条，自动入库撤回 ${cleaned.auto_imports_revoked} 条。`
    );
  } catch (error) {
    toast(`校正历史结果失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

async function syncValidatorLibrary() {
  const button = $("#sync-validators");
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const data = await api("/api/library/import-validators", { method: "POST" });
    await loadLibrary();
    const added = data.inserted_addresses || [];
    const locked = data.locked_addresses || [];
    const cacheText = data.from_cache ? "（使用 5 分钟内缓存）" : "";
    const parts = [];
    if (added.length) parts.push(`新增 ${added.length} 个验证者地址`);
    if (locked.length) parts.push(`${locked.length} 个已有地址补上了验证者标记`);
    if (!added.length && !locked.length) parts.push("没有新增验证者地址，名单已是最新");
    const corrected = await autoCorrectAfterSync();
    toast(
      `验证者同步完成：${parts.join("；")}。名单共 ${data.official_total ?? 0} 个${cacheText}。` +
      "这些地址会作为关联终点，查到即终止，不再向下扩展。" +
      corrected
    );
  } catch (error) {
    toast(`验证者地址同步失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "同步验证者地址";
  }
}

// -- 自动入库轮询 -----------------------------------------------------------
// 0.9.0 起只剩本地索引一条链路，轮询只干两件事：把流水线心跳/入库数取回来，
// 入库数涨了就刷新地址列表。定时器与它绑定的状态放在这里。
let watchPollTimer = null;
// 0.8.49：本地索引流水线的「活着」证明。一次流水线可能不到 1 秒就跑完，
// 接口轮询几乎抓不到 running；追平后累计数字也不涨，面板会像死了一样。
// 这一组负责每秒更新的倒计时、进度条，以及 running 状态的最短显示时长。
let sweepTickTimer = null;
let sweepRunningUntil = 0;

/* 本地索引流水线的实时展示。
   ------------------------------------------------------------------------
   0.9.0 起这是地址库唯一的自动入库链路（本地索引 × 地址库求交集，零 API）。
   逐地址问 API 的巡检和它的进度条已经整条删掉，所以这里不再需要「和上面
   那个进度条区分」的解释。

   三种状态要能一眼分清：
     已关闭   —— 开关关掉了，这条不干活
     正在跑   —— running=true（调度器此刻正在处理），绿点 + 呼吸
     等待中   —— 开关开着、但这一刻不在处理（30 秒一轮的间隙），灰点
   再加一个「落后多少块」，让用户知道本地索引有没有跟上链。 */
function stopSweepTicker() {
  if (sweepTickTimer) {
    clearInterval(sweepTickTimer);
    sweepTickTimer = null;
  }
}

function updateSweepTicker() {
  const countdown = $("#sweep-countdown");
  const bar = $("#sweep-activity-bar");
  if (!countdown && !bar) {
    stopSweepTicker();
    return;
  }
  const enabled = state.sweepEnabled !== false;
  const total = Number(state.sweepTickSeconds || 30);
  const left = Math.max(0, Math.ceil(((state.sweepNextAt || 0) - Date.now()) / 1000));
  if (countdown) {
    countdown.textContent = enabled ? `距下一轮 ${left}s` : "已关闭";
    countdown.classList.toggle("off", !enabled);
  }
  if (bar) {
    const ratio = enabled ? Math.max(0, Math.min(1, 1 - left / total)) : 0;
    bar.style.width = `${(ratio * 100).toFixed(1)}%`;
  }
}

function startSweepTicker() {
  if (sweepTickTimer) return;
  updateSweepTicker();
  sweepTickTimer = setInterval(updateSweepTicker, 1000);
}

function renderSweepPanel(data) {
  const box = $("#sweep-panel");
  if (!box) {
    stopSweepTicker();
    return;
  }
  const sweep = data?.sweep;
  if (!sweep) {
    box.classList.add("hidden");
    stopSweepTicker();
    return;
  }
  box.classList.remove("hidden");

  const dot = $("#sweep-dot");
  const title = $("#sweep-title");
  const rate = $("#sweep-rate");
  const meta = $("#sweep-meta");
  const hint = $("#sweep-hint");
  const enabled = sweep.enabled !== false;
  const runningNow = enabled && Boolean(sweep.running);
  // 一次流水线可能一闪而过，抓到后至少显示 2.5 秒，别让它一闪就没。
  if (runningNow) sweepRunningUntil = Date.now() + 2500;
  const running = enabled && (runningNow || Date.now() < sweepRunningUntil);
  const heartbeatAge = sweep.heartbeat_seconds_ago;
  const hasHeartbeat = heartbeatAge !== null && heartbeatAge !== undefined;
  const alive = enabled && (runningNow || (hasHeartbeat && Number(heartbeatAge) <= 90));
  box.classList.toggle("is-alive", alive);

  // 倒计时在本地每秒推进，接口轮询只负责把基准时间校正回后端口径。
  state.sweepEnabled = enabled;
  state.sweepTickSeconds = Number(sweep.tick_seconds || 30);
  state.sweepNextAt = Date.now() + Math.max(0, Number(sweep.next_tick_in_seconds || 0)) * 1000;
  startSweepTicker();

  if (dot) {
    dot.className = `sweep-dot${!enabled ? " off" : running ? " running" : " idle"}`;
  }
  if (title) {
    title.textContent = !enabled
      ? "本地索引流水线 · 已关闭"
      : running
        ? "本地索引流水线 · 正在处理"
        : alive
          ? "本地索引流水线 · 运行中（等待下一轮）"
          : "本地索引流水线 · 等待首轮";
  }
  if (rate) {
    rate.textContent = enabled ? "不消耗 API 额度" : "开关已关";
    rate.classList.toggle("off", !enabled);
  }

  if (meta) {
    if (!enabled) {
      meta.innerHTML = '<span>已关闭：勾选「本地索引流水线」再点「保存设置」即可重新开启。</span>';
    } else if (!sweep.initialized) {
      meta.innerHTML = '<span>已启用，等下一轮流水线开始时建立游标（从当前区块往后，不回扫历史）。</span>';
    } else {
      const parts = [
        `已处理 <b>${number(sweep.scanned_total || 0)}</b> 笔`,
        `命中库里地址 <b>${number(sweep.hits_total || 0)}</b> 条`,
        `已入库 <b>${number(sweep.inserted_total || 0)}</b> 个`,
        `处理到区块 <b>${number(sweep.last_block || 0)}</b>`,
      ];
      meta.innerHTML = parts.map((item) => `<span>${item}</span>`).join("");
    }
  }

  const pulse = $("#sweep-pulse");
  if (pulse) {
    if (!enabled) {
      pulse.textContent = "开关已关：调度器仍按节奏检查，但这一轮不会处理数据。";
    } else {
      const ago = hasHeartbeat
        ? `最近一轮 ${Math.round(Number(heartbeatAge))} 秒前`
        : "等待首轮";
      pulse.innerHTML =
        `已跑 <b>${number(sweep.tick_count || 0)}</b> 轮 · ${ago} · ` +
        `本轮扫描 <b>${number(sweep.last_scanned || 0)}</b> 笔 / ` +
        `<b>${number(sweep.last_duration_ms || 0)}</b> ms`;
    }
  }

  if (hint) {
    const notes = [];
    let warn = false;
    if (!enabled) {
      notes.push("本地索引流水线已关停，地址库不会自动收录新地址；打开上面的开关即可恢复。");
    } else if (sweep.initialized && sweep.lag_blocks > 0) {
      const blocks = Number(sweep.lag_blocks) || 0;
      const minutes = Math.round((blocks * 12) / 60);
      if (blocks > 200) {
        notes.push(
          `本地索引还有 ${number(blocks)} 个块没处理（约 ${minutes} 分钟），正在补齐；补齐后库里地址的新往来会立刻入库。`,
        );
        warn = true;
      } else {
        notes.push(`落后 ${number(blocks)} 个块，下一轮（约 30 秒内）就会追上。`);
      }
    } else if (sweep.initialized) {
      notes.push(
        "已跟上链：库里地址一有新转账或代币转移，累计达到阈值就直接入库。不消耗 Taostats 额度，也不受每日上限和手动查询让路影响。",
      );
    }
    // 上一轮什么时候跑完的，用来判断是不是真在动。
    if (enabled && sweep.last_done_at) {
      notes.push(`上次处理：${historyTime(sweep.last_done_at)}。`);
    }
    hint.textContent = notes.join(" ");
    hint.classList.toggle("warn", warn);
  }
}

function stopWatchPolling() {
  if (watchPollTimer) {
    clearTimeout(watchPollTimer);
    watchPollTimer = null;
  }
}

function scheduleWatchPolling(delay = 3000) {
  stopWatchPolling();
  watchPollTimer = setTimeout(async () => {
    watchPollTimer = null;
    const data = await loadWatchStatus();
    // 流水线 30 秒一轮、单轮可能不到 1 秒；轮询太慢会整块静止，
    // 让人以为没在工作。3 秒足够抓到 running，也不至于打爆接口。
    if (!document.hidden) scheduleWatchPolling(3000);
    else scheduleWatchPolling(30000);
    // 流水线入库算「库变了」：inserted_total 一直涨就刷新地址库列表。
    // 这段轮询只在地址库页启动（见 navigate），所以不必再判视图。
    const sweptNow = Number(data?.sweep?.inserted_total || 0);
    const sweptBefore = Number(state.watchStatus?.sweep?.inserted_total || 0);
    if (sweptNow > sweptBefore) await loadLibrary();
  }, delay);
}

function autoImportStatusText(data) {
  const config = data.config || {};
  const sweep = data.sweep || {};
  const parts = [];
  parts.push(config.sweep_enabled === false ? "流水线已关闭" : "流水线运行中");
  if (config.auto_import === false) parts.push("自动入库已关闭");
  parts.push(`累计自动入库 ${data.imported || 0} 个`);
  if (data.pending_candidates) parts.push(`待达标候选 ${data.pending_candidates} 个`);
  if (sweep.tick_count) parts.push(`已跑 ${sweep.tick_count} 轮`);
  parts.push("全部由本地索引产生，不消耗查询额度");
  return `自动入库：${parts.join(" · ")}`;
}

// 用户正在编辑这四个字段时，后台轮询不能把输入值改回旧状态。
let watchConfigDirty = false;
const WATCH_CONFIG_SELECTORS = [
  "#watch-threshold", "#watch-window-days", "#watch-auto-import", "#watch-sweep",
];

function markWatchConfigDirty() {
  watchConfigDirty = true;
  const button = $("#watch-save");
  if (button) button.classList.add("is-dirty");
}

function clearWatchConfigDirty() {
  watchConfigDirty = false;
  const button = $("#watch-save");
  if (button) button.classList.remove("is-dirty");
}

function fillWatchConfig(config, options = {}) {
  if (!config) return;
  if (watchConfigDirty && options.force !== true) return;
  const threshold = $("#watch-threshold");
  if (threshold) threshold.value = String(config.threshold_tao ?? 15);
  const windowDays = $("#watch-window-days");
  if (windowDays) windowDays.value = String(config.candidate_window_days ?? 30);
  const autoImport = $("#watch-auto-import");
  if (autoImport) autoImport.checked = config.auto_import !== false;
  const sweep = $("#watch-sweep");
  if (sweep) sweep.checked = config.sweep_enabled !== false;
}

WATCH_CONFIG_SELECTORS.forEach((selector) => {
  const control = $(selector);
  if (!control) return;
  control.addEventListener("input", markWatchConfigDirty);
  control.addEventListener("change", markWatchConfigDirty);
});

async function loadWatchStatus() {
  const label = $("#watch-status");
  try {
    const data = await api("/api/watch/status");
    fillWatchConfig(data.config);
    if (label) label.textContent = autoImportStatusText(data);
    state.watchStatus = data;
    renderSweepPanel(data);
    return data;
  } catch (_) {
    if (label) label.textContent = "自动入库：读取失败";
    return null;
  }
}

async function saveWatchConfig() {
  const thresholdValue = $("#watch-threshold")?.value.trim() ?? "";
  const windowValue = $("#watch-window-days")?.value.trim() ?? "";
  const threshold = thresholdValue === "" ? Number.NaN : Number(thresholdValue);
  const windowDays = windowValue === "" ? Number.NaN : Number(windowValue);
  if (!Number.isFinite(threshold) || threshold < 0) {
    toast("自动入库阈值必须是大于等于 0 的数字。", true);
    return;
  }
  if (!Number.isInteger(windowDays) || windowDays < 1 || windowDays > 365) {
    toast("候选保留天数必须是 1–365 的整数。", true);
    return;
  }
  const payload = {
    threshold_tao: threshold,
    candidate_window_days: windowDays,
    auto_import: Boolean($("#watch-auto-import")?.checked),
    sweep_enabled: Boolean($("#watch-sweep")?.checked),
  };
  const button = $("#watch-save");
  if (button) {
    button.disabled = true;
    button.textContent = "保存中…";
  }
  try {
    const saved = await api("/api/watch/config", { method: "POST", body: JSON.stringify(payload) });
    clearWatchConfigDirty();
    fillWatchConfig(saved, { force: true });
    await loadWatchStatus();
    scheduleWatchPolling(3000);
    toast(
      `设置已保存：阈值 ${saved.threshold_tao} TAO，` +
        `候选保留 ${saved.candidate_window_days} 天，` +
        `${saved.auto_import ? "开启" : "关闭"}自动入库，` +
        `${saved.sweep_enabled ? "开启" : "关闭"}本地索引流水线。`,
    );
  } catch (error) {
    toast(`保存设置失败：${error.message}`, true);
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "保存设置";
    }
  }
}

async function toggleWatchLogs() {
  const panel = $("#watch-log-panel");
  if (!panel) return;
  const willShow = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !willShow);
  if (willShow) await loadWatchLogs();
}

// 入库日志里的「当前角色」：地址现在被判定成什么，决定给不给标记按钮。
const WATCH_ROLE_LABELS = {
  EXCHANGE: "交易所",
  VALIDATOR: "验证者",
  PUBLIC: "公共地址",
};

function watchRoleOf(item) {
  const names = (item.current_categories || []).map((name) => String(name).toUpperCase());
  for (const role of ["EXCHANGE", "VALIDATOR", "PUBLIC"]) {
    if (names.includes(role)) return role;
  }
  return "";
}

function watchLogHtml(item) {
  const kind = item.kind === "stake" ? "代币转移" : item.kind === "mixed" ? "转账 + 代币转移" : "普通转账";
  const revoked = item.status === "revoked";
  const state = revoked
    ? '<span class="tag warn">已撤回</span>'
    : '<span class="tag">已入库</span>';
  const role = watchRoleOf(item);
  const roleTag = role
    ? `<span class="tag">已标为${esc(WATCH_ROLE_LABELS[role])}</span>`
    : "";
  // 地址库里的地址可能已被手工删掉（撤回或整理时），要如实说明。
  const gone = !revoked && item.in_library === false
    ? '<span class="tag warn">已不在地址库</span>'
    : "";

  // 撤回按钮：已撤回的不给；已被判成系统角色的也不需要再撤。
  const actions = [];
  if (!revoked) {
    actions.push(
      `<button class="ghost note-save" data-revoke-import="${item.id}" type="button" title="从地址库删掉这条自动入库记录，之后自动入库不再收它">仅撤回</button>`,
    );
    if (!role) {
      for (const [key, label] of [
        ["exchange", "交易所"],
        ["validator", "验证者"],
        ["public", "公共地址"],
      ]) {
        actions.push(
          `<button class="ghost note-save mark-role" data-revoke-and-mark="${item.id}"
             data-mark-role="${key}" data-mark-address="${esc(item.address)}" type="button"
             title="撤回这条自动入库，并标为${label}（移入系统分组，以后自动入库不再收它）">标为${label}</button>`,
        );
      }
    }
  }

  return `<div class="watch-log-item" data-log-id="${item.id}">
    <div class="watch-log-line">${addressLink(item.address, shortAddr(item.address))}${state}${roleTag}${gone}
      <span class="tag">${esc(item.book || "未归属")}</span>
      <strong>${esc(formatTao(item.amount_tao))} TAO</strong>
      <small>${esc(kind)} · ${item.tx_count || 0} 笔转账 / ${item.stake_count || 0} 笔代币</small>
      <button class="ghost note-save watch-log-toggle" data-watch-log-toggle="${item.id}" type="button"
        aria-expanded="false" title="展开看完整地址、触发地址和判定依据">详情</button>
      ${actions.join("")}
    </div>
    <small class="watch-log-reason">${esc(item.reason || "")}</small>
    <small class="watch-log-time">${esc(historyTime(item.created_at))} · 触发地址 <code>${esc(shortAddr(item.trigger_address))}</code></small>
    <div class="watch-log-detail hidden" id="watch-log-detail-${item.id}">
      <div class="watch-log-field">
        <span>入库地址</span>
        ${addressLink(item.address, item.address)}
        <button class="ghost note-save" data-copy-address="${esc(item.address)}" type="button">复制</button>
      </div>
      <div class="watch-log-field">
        <span>触发地址</span>
        ${item.trigger_address ? addressLink(item.trigger_address, item.trigger_address) : "<code>—</code>"}
        ${item.trigger_address ? `<button class="ghost note-save" data-copy-address="${esc(item.trigger_address)}" type="button">复制</button>` : ""}
      </div>
      <div class="watch-log-field">
        <span>归属 / 触发库</span>
        <code>${esc(item.book || "未归属")} · ${esc(item.trigger_book || "未归属")}</code>
      </div>
      <div class="watch-log-field">
        <span>区块范围</span>
        <code>${item.first_block || 0} → ${item.last_block || 0}</code>
      </div>
      <div class="watch-log-field">
        <span>当前分类</span>
        <code>${esc((item.current_categories || []).join(" / ") || (item.in_library === false ? "已不在地址库" : "—"))}</code>
      </div>
      <div class="watch-log-field">
        <span>登记时间</span>
        <code>${esc(historyTime(item.created_at))}</code>
        ${revoked && item.revoked_at ? `<span class="watch-log-note">撤回于 ${esc(historyTime(item.revoked_at))}</span>` : ""}
      </div>
    </div>
  </div>`;
}

async function loadWatchLogs() {
  const list = $("#watch-log-list");
  const count = $("#watch-log-count");
  const status = $("#watch-log-filter")?.value ?? "active";
  if (!list) return;
  list.innerHTML = '<div class="placeholder">读取中…</div>';
  try {
    const data = await api(`/api/library/auto-import-log?limit=100&status=${encodeURIComponent(status)}`);
    if (count) count.textContent = `共 ${data.total} 条`;
    if (!data.items.length) {
      list.innerHTML = '<div class="placeholder">还没有自动入库记录。流水线发现达标的新地址后会写在这里。</div>';
      return;
    }
    list.innerHTML = data.items.map(watchLogHtml).join("");
  } catch (error) {
    list.innerHTML = `<div class="placeholder">读取失败：${esc(error.message)}</div>`;
  }
}

async function revokeWatchImport(logId) {
  try {
    const data = await api(`/api/library/auto-import-log/${logId}/revoke`, { method: "POST" });
    toast(data.removed ? "已撤回：地址已从地址库删除，之后自动入库不会再收它。" : "已标记撤回：该地址是人工记录，只停止自动入库。");
    await loadWatchLogs();
    await loadLibrary();
    await loadWatchStatus();
  } catch (error) {
    toast(`撤回失败：${error.message}`, true);
  }
}

// 「撤回 + 标为系统角色」：用户要求点一下就同时做这两件事。
// 只撤回不下结论 → 下次自动入库又把它收回来；只下结论不撤回 → 日志里留着
// active 记录，看着像「它还在库里」。所以后端合成一个接口，前端只负责确认。
const REVOKE_MARK_LABELS = {
  exchange: "交易所",
  validator: "验证者",
  public: "公共地址",
};

async function revokeAndMarkWatchImport(logId, role, address) {
  const label = REVOKE_MARK_LABELS[role] || role;
  const ok = window.confirm(
    `把这个地址标为「${label}」？\n\n` +
      `会做两件事：\n` +
      `1. 撤回这条自动入库记录，之后自动入库不再收它；\n` +
      `2. 标为${label}并移出当前地址库（归到「${label}」分组）。\n\n` +
      `地址：${address || "（按日志记录）"}`,
  );
  if (!ok) return;
  try {
    const data = await api(`/api/library/auto-import-log/${logId}/revoke-and-mark`, {
      method: "POST",
      body: JSON.stringify({ role, address: address || "" }),
    });
    // toast 是覆盖式的：两条会互相吞掉，所以合成一条。
    const archive = (data.correction || {}).archives || {};
    const pruned = (archive.changed || archive.related_removed)
      ? " 历史查询结果已按新判定重新剪枝。"
      : "";
    toast(`已撤回并标为${label}，之后自动入库不再收它。${pruned}`);
    await loadWatchLogs();
    await loadLibrary();
    await loadWatchStatus();
  } catch (error) {
    toast(`撤回并标记失败：${error.message}`, true);
    // 可能是「已撤回但标记失败」，刷新一下让界面反映真实状态。
    await loadWatchLogs();
    await loadLibrary();
  }
}

function toggleWatchLogDetail(logId, button) {
  const detail = $(`#watch-log-detail-${logId}`);
  if (!detail) return;
  const willShow = detail.classList.contains("hidden");
  detail.classList.toggle("hidden", !willShow);
  if (button) {
    button.textContent = willShow ? "收起" : "详情";
    button.setAttribute("aria-expanded", willShow ? "true" : "false");
  }
}

// 官方交易所名单默认导入：服务启动时后台同步一次，这里只负责显示状态和提示新增。
async function refreshExchangeSyncStatus() {
  const label = $("#exchange-sync-status");
  try {
    const data = await api("/api/library/exchange-sync");
    if (label) {
      const when = data.synced_at ? historyTime(data.synced_at) : "尚未同步";
      const err = data.error ? ` · 上次失败：${data.error}` : "";
      label.textContent = `官方交易所：${data.official_total || 0} 个 · 最近同步 ${when}（北京时间）${err}`;
    }
    return data;
  } catch (_) {
    if (label) label.textContent = "官方交易所：状态读取失败";
    return null;
  }
}

function describeSubnetOwnerItems(items, limit = 6) {
  const list = (items || []).filter((item) => item && Number.isFinite(Number(item.netuid)));
  const shown = list.slice(0, limit).map((item) => `SN${item.netuid} ${item.name || "未命名"}`);
  const rest = list.length - shown.length;
  return `${shown.join("、")}${rest > 0 ? ` 等 ${list.length} 个` : ""}`;
}

function describeSubnetOwnerChanges(items, limit = 20) {
  const list = (items || []).filter((item) => item && Number.isFinite(Number(item.netuid)));
  const shown = list.slice(0, limit);
  const text = shown.map((item) => {
    const head = `SN${item.netuid} ${item.name || "未命名"}`;
    const changes = [];
    if (item.old_name && item.old_name !== item.name) {
      changes.push(`名称 ${item.old_name} → ${item.name || "未命名"}`);
    }
    if (item.old_address && item.old_address !== item.address) {
      changes.push(`项目方 ${shortAddr(item.old_address)} → ${shortAddr(item.address)}`);
    } else if (item.address) {
      changes.push(`项目方 ${shortAddr(item.address)}`);
    }
    if (item.previous_book) {
      changes.push(`地址库 ${item.previous_book} → SN${item.netuid}`);
    }
    if (Number(item.cleared_addresses) > 0) {
      changes.push(`清理旧库 ${number(item.cleared_addresses)} 条地址`);
    }
    return `${head}（${changes.join("；")}）`;
  }).join("、");
  return `${text}${list.length > shown.length ? ` 等 ${list.length} 个` : ""}`;
}

async function refreshSubnetOwnerSyncStatus() {
  const label = $("#subnet-owner-sync-status");
  try {
    const data = await api("/api/library/subnet-owner-sync");
    if (label) {
      const when = data.synced_at ? historyTime(data.synced_at) : "尚未同步";
      const err = data.error ? ` · 上次失败：${data.error}` : "";
      label.textContent = `项目方地址：活跃 ${data.active_total || 0} 个子网 · 归档 ${data.archived_total || 0} 个 · 最近同步 ${when}（北京时间）${err}`;
    }
    return data;
  } catch (_) {
    if (label) label.textContent = "项目方地址：状态读取失败";
    return null;
  }
}

async function syncSubnetOwnerLibrary() {
  const button = $("#sync-subnet-owners");
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const data = await api("/api/library/import-subnet-owners", { method: "POST" });
    await loadLibrary();
    const parts = [];
    if (data.inserted) {
      parts.push(`新增 ${data.inserted} 个：${describeSubnetOwnerChanges(data.inserted_items, 6)}`);
    }
    if (data.updated) {
      parts.push(`更新 ${data.updated} 个：${describeSubnetOwnerChanges(data.updated_items)}`);
    }
    if (data.restored) {
      parts.push(`重新注册 ${data.restored} 个：${describeSubnetOwnerChanges(data.restored_items)}`);
    }
    if (data.archived) {
      parts.push(`归档 ${data.archived} 个已注销子网：${describeSubnetOwnerChanges(data.archived_items)}`);
    }
    if (data.owner_reassigned) {
      parts.push(`重归属 ${data.owner_reassigned} 个项目方：${describeSubnetOwnerChanges(data.owner_reassigned_items)}`);
    }
    if (data.owner_conflicts && data.owner_conflicts.length) {
      parts.push(`${data.owner_conflicts.length} 个地址同时归属多个项目方库，当前需人工确认`);
    }
    if (!parts.length) parts.push("没有变化，链上项目方名单已是最新");
    toast(`项目方地址同步完成：${parts.join("；")}。当前活跃 ${data.active_total || 0} 个子网。`);
    await refreshSubnetOwnerSyncStatus();
  } catch (error) {
    toast(`项目方地址同步失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "同步项目方地址";
  }
}

async function checkExchangeSyncNotice() {
  const data = await refreshExchangeSyncStatus();
  if (!data || !data.notify) return;
  const pending = data.pending || [];
  if (!pending.length) return;
  // 新增的排在前面提示；已存在但补了标记的只报数量，避免一次弹太长。
  const inserted = new Set((data.last_inserted || []).map((item) => item.address));
  const added = pending.filter((item) => inserted.has(item.address));
  const relabeled = pending.length - added.length;
  const parts = [];
  if (added.length) parts.push(`新增 ${added.length} 个官方交易所地址：${describeExchangeAddresses(added)}`);
  if (relabeled > 0) parts.push(`${relabeled} 个已有地址已锁定为官方交易所`);
  toast(`官方交易所名单已自动导入（${parts.join("；")}）。官方地址判定固定，不能人工改判。`);
  try {
    await api("/api/library/exchange-sync/ack", { method: "POST" });
  } catch (_) { /* 提示失败不影响使用，下次再提示 */ }
}

// -- 查询记录（历史结果） -------------------------------------------------
const HISTORY_PAGE_SIZE = 20;

function historyStatus(value) {
  return ({
    complete: ["已完成", ""],
    cancelled: ["已停止", "warn"],
    failed: ["失败", "bad"],
  })[value] || [value || "-", ""];
}

function historyTable(items) {
  if (!items.length) {
    return '<div class="placeholder">还没有查询记录。完成一次关联查询（分轮或单轮）后会自动保存在这里。</div>';
  }
  return `<table><thead><tr><th>完成时间（北京）</th><th>发起地址</th><th>状态</th><th>关联地址</th><th>地址库命中</th><th>轮次 / 请求</th><th>操作</th></tr></thead><tbody>${items.map((item) => {
    const [statusText, statusTone] = historyStatus(item.status);
    const kindText = item.kind === "job" ? "分轮" : "单轮";
    const hit = item.library_hit_count
      ? `<span class="tag warn">${number(item.library_hit_count)}</span>`
      : "-";
    return `<tr><td class="mono history-time">${esc(historyTime(item.created_at))}</td><td class="mono address"><div class="address-main"><code title="${esc(item.seed)}">${esc(shortAddr(item.seed))}</code><button class="ghost copy-address" data-copy-address="${esc(item.seed)}" title="复制完整地址" type="button">复制</button></div></td><td><span class="tag ${statusTone}">${esc(statusText)}</span><span class="history-kind">${esc(kindText)}</span></td><td class="amount">${number(item.related_count)}</td><td class="amount">${hit}</td><td class="mono">${number(item.rounds)} / ${number(item.requests)}</td><td><div class="history-row-actions"><button class="secondary note-save" data-history-view="${item.id}" type="button">查看结果</button><button class="ghost note-save" data-history-export="txt" data-history-id="${item.id}" type="button">导出地址</button><button class="ghost note-save" data-history-export="json" data-history-id="${item.id}" type="button">导出 JSON</button><button class="ghost note-save" data-history-sync="${item.id}" type="button">同步地址库</button><button class="danger note-save" data-history-delete="${item.id}" type="button">删除</button></div></td></tr>`;
  }).join("")}</tbody></table>`;
}

async function loadHistory(offset = state.history.offset) {
  try {
    const data = await api(`/api/relations/history?limit=${HISTORY_PAGE_SIZE}&offset=${offset}`);
    state.history = { offset: data.offset, total: data.total, items: data.items };
    $("#history-table").innerHTML = historyTable(data.items);
    $("#history-count").textContent = `${number(data.total)} 条`;
    const page = Math.floor(data.offset / HISTORY_PAGE_SIZE) + 1;
    const pages = Math.max(1, Math.ceil(data.total / HISTORY_PAGE_SIZE));
    $("#history-page").textContent = `第 ${page} / ${pages} 页`;
    $("#history-prev").disabled = data.offset <= 0;
    $("#history-next").disabled = data.offset + HISTORY_PAGE_SIZE >= data.total;
  } catch (error) {
    $("#history-table").innerHTML = `<div class="placeholder">查询记录加载失败：${esc(error.message)}</div>`;
    toast(`查询记录加载失败：${error.message}`, true);
  }
}

async function viewHistoryRecord(id, button) {
  // 经公网隧道访问时，一条历史记录可能要传 1~2MB，光等就要十几秒。
  // 以前这里既没有加载态也没有提示，用户看到的就是"点了完全没反应"。
  const label = button ? button.textContent : "";
  if (button) {
    button.disabled = true;
    button.textContent = "读取中…";
  }
  const slowTimer = window.setTimeout(() => {
    if (button) button.textContent = "仍在读取…";
    toast("这条历史记录较大，经隧道传输需要点时间，请稍候…");
  }, 3000);
  try {
    const data = await api(`/api/relations/history/${id}`);
    if (!data.result) {
      toast("这条记录没有可展示的结果。", true);
      return;
    }
    const relatedCount = (data.result.related || []).length;
    // 失败的记录也留档：没有关联地址时直接把失败原因说出来，别让人以为记录是空的。
    if (data.item.status === "failed" && !relatedCount) {
      const reasons = data.result.warnings || [];
      toast(`这条记录是失败的查询（${historyTime(data.item.created_at)}）：${reasons[reasons.length - 1] || "没有取到数据。"}`, true);
      return;
    }
    navigate("scan");
    state.removedAddresses.clear();
    state.exchangePruned.clear();
    state.page = 1;
    renderResult(data.result);
    toast(`已载入历史记录 #${id}（${historyTime(data.item.created_at)}，北京时间）：${relatedCount} 个关联地址。`);
    const panel = $("#result");
    if (panel) panel.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) {
    toast(`历史记录读取失败：${error.message}`, true);
  } finally {
    window.clearTimeout(slowTimer);
    if (button) {
      button.disabled = false;
      button.textContent = label || "查看结果";
    }
  }
}

async function exportHistoryRecord(id, format) {
  try {
    const depthSelect = $("#history-export-depth");
    const depth = depthSelect && depthSelect.value !== "all" ? depthSelect.value : "";
    const depthQuery = depth ? `&depth=${encodeURIComponent(depth)}` : "";
    const response = await fetch(`/api/relations/history/${id}/export?format=${encodeURIComponent(format)}${depthQuery}`);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || `导出失败 (${response.status})`);
    }
    const blob = await response.blob();
    const disposition = response.headers.get("content-disposition") || "";
    const matched = disposition.match(/filename="([^"]+)"/);
    const filename = matched ? matched[1] : `bittensor-history-${id}.${format}`;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    toast(depth
      ? `历史记录 #${id} 的 ${depth} 级关联地址已导出为 ${format.toUpperCase()}。`
      : `历史记录 #${id} 已导出为 ${format.toUpperCase()}（全部层级）。`);
  } catch (error) {
    toast(`历史记录导出失败：${error.message}`, true);
  }
}

async function deleteHistoryRecord(id) {
  if (!window.confirm("确定删除这条查询记录？删除后无法恢复（地址库中的地址不受影响）。")) return;
  try {
    await api(`/api/relations/history/${id}`, { method: "DELETE" });
    await loadHistory(Math.max(0, state.history.offset));
    toast("查询记录已删除。");
  } catch (error) {
    toast(`删除失败：${error.message}`, true);
  }
}

async function clearHistory() {
  if (!state.history.total) { toast("当前没有查询记录。"); return; }
  if (!window.confirm(`确定清空全部 ${state.history.total} 条查询记录？此操作不可撤销，地址库不受影响。`)) return;
  try {
    const result = await api("/api/relations/history/clear", { method: "POST" });
    await loadHistory(0);
    toast(`已清空 ${result.deleted} 条查询记录。`);
  } catch (error) {
    toast(`清空失败：${error.message}`, true);
  }
}

// -- 关联地址同步进地址库 -------------------------------------------------
async function syncAddresses({ seed, related, mode = "all", category = "其他", label = "", book = "" }) {
  // 允许传行对象（结果表）或地址字符串（已过白名单筛的纯地址清单）。
  const addresses = (related || [])
    .map((row) => (typeof row === "string" ? row : row?.address))
    .filter(Boolean);
  return api("/api/relations/sync-library", {
    method: "POST",
    body: JSON.stringify({
      seed: seed || "",
      addresses,
      include_seed: true,
      category,
      label,
      book,
      only_library_matched: mode === "matched",
    }),
  });
}

/* 同步目标：自建库名 + 人工命名的标签组，去重后作为下拉选项。 */
function libraryGroupChoices() {
  const books = [];
  const labels = [];
  (state.library || []).forEach((row) => {
    if (row.book) {
      if (!books.includes(row.book)) books.push(row.book);
    } else if (row.label_custom && !labels.includes(row.label)) {
      labels.push(row.label);
    }
  });
  books.sort((a, b) => a.localeCompare(b, "zh"));
  labels.sort((a, b) => a.localeCompare(b, "zh"));
  return [
    ...books.map((name) => ({ value: `book:${name}`, text: `${name} · 自建地址库` })),
    ...labels.map((name) => ({ value: `label:${name}`, text: `${name} · 标签组` })),
  ];
}

function fillSyncGroupSelect() {
  const choices = libraryGroupChoices();
  ["#sync-label-group", "#history-sync-group"].forEach((selector) => {
    const select = $(selector);
    if (!select) return;
    const previous = select.value;
    select.innerHTML = '<option value="__new__">＋ 新建标签组（默认用起始地址后四位）</option>'
      + choices.map((item) => `<option value="${esc(item.value)}">${esc(item.text)}</option>`).join("");
    if (previous && [...select.options].some((option) => option.value === previous)) {
      select.value = previous;
    } else if (previous === "__new__") {
      select.value = "__new__";
    }
  });
  updateSyncNewLabelRow();
}

function updateSyncNewLabelRow() {
  const select = $("#sync-label-group");
  const row = $("#sync-new-label-row");
  if (!select || !row) return;
  row.classList.toggle("hidden", select.value !== "__new__");
}

function groupValueForAddress(address) {
  const row = (state.library || []).find((item) => item.address === address);
  if (!row) return "";
  if (row.book) return `book:${row.book}`;
  if (row.label_custom) return `label:${row.label}`;
  return "";
}

function defaultSyncGroupValue() {
  const data = state.lastResult;
  if (!data) return "__new__";
  const addresses = [data.seed, ...(data.library_matches || []).map((item) => item.address)];
  for (const address of addresses) {
    const value = groupValueForAddress(address);
    if (value) return value;
  }
  return "__new__";
}

function updateSyncHint() {
  const hint = $("#sync-hint");
  const select = $("#sync-label-group");
  if (!hint || !select || !state.lastResult) return;
  const data = state.lastResult;
  const libraryHitCount = (data.library_matches || []).length;
  const target = select.value;
  const targetText = target === "__new__"
    ? "将新建一个标签组"
    : `将合并进「${target.replace(/^(book|label):/, "")}」，不另起新组`;
  // 同步跟随结果表的可见集合（层级 + 强度 + 金额 + 手动移除/剪枝），
  // 所以提示里报的是"当前能同步几个"，不是 lastResult 的全量。
  const visible = relatedVisibleRows().length;
  const total = (data.related || []).length;
  const hidden = total - visible;
  const hiddenText = hidden > 0 ? `（另有 ${hidden} 个被层级/强度/金额筛选隐藏，不会同步）` : "";
  hint.textContent = `本次 ${visible} 个关联地址 + 发起地址${hiddenText}；命中已知地址库 ${libraryHitCount} 个，${targetText}。`;
}

function applyDefaultSyncGroup(force = false) {
  const select = $("#sync-label-group");
  if (!select) return;
  const seed = state.lastResult?.seed || "";
  const seedChanged = state.syncTargetSeed !== seed;
  if (force || seedChanged || !state.syncTargetTouched) {
    if (seedChanged) state.syncTargetTouched = false;
    state.syncTargetSeed = seed;
    const value = defaultSyncGroupValue();
    select.value = [...select.options].some((option) => option.value === value) ? value : "__new__";
    if (select.value === "__new__") $("#sync-label").value = "";
  }
  updateSyncNewLabelRow();
  updateSyncHint();
  syncCategoryForTarget();
}

function syncCategoryForTarget() {
  const select = $("#sync-label-group");
  const categorySelect = $("#sync-category");
  if (!select || !categorySelect) return;
  const target = select.value;
  if (target === "__new__") return;
  const name = target.replace(/^(book|label):/, "");
  const rows = (state.library || []).filter((row) => (
    target.startsWith("book:")
      ? row.book === name
      : !row.book && row.label_custom && row.label === name
  ));
  const categories = [...new Set(rows.map((row) => row.category))];
  // 交易所 / 验证者 / 系统 是过滤用的系统分类，同步时不能选，保持用户自选分类。
  const systemCategories = ["EXCHANGE", "VALIDATOR", "系统"];
  if (categories.length !== 1 || systemCategories.includes(categories[0])) return;
  if ([...categorySelect.options].some((option) => option.value === categories[0])) {
    categorySelect.value = categories[0];
  }
}

function syncTargetPayload(target, newLabel = "") {
  if (!target || target === "__new__") {
    return { label: String(newLabel || "").trim(), book: "" };
  }
  if (target.startsWith("book:")) {
    const name = target.slice(5);
    return { label: name, book: name };
  }
  return { label: target.slice(6), book: "" };
}

function syncSummary(result) {
  const parts = [`新增 ${result.inserted} 个`, `已存在 ${result.existing} 个`];
  if (result.recategorized) parts.push(`归入「${result.category}」${result.recategorized} 个`);
  if (result.matched) parts.push(`命中地址库 ${result.matched} 个`);
  if (result.invalid) parts.push(`跳过无效 ${result.invalid} 个`);
  return parts.join("，");
}

/* 新建地址库：把当前结果的可导入地址打上库名存进地址库，
   规则与导出 TXT 一致——已确认交易所、验证者和公共地址剔除。 */
function seedIsPublicAddress(data) {
  return (data.seed_library_matches || []).some((entry) => {
    const category = String(entry.category || "").toUpperCase();
    if (category === "VALIDATOR") return true;
    if (category === "PUBLIC") return true;
    return category === "EXCHANGE" && Boolean(entry.exchange_confirmed);
  });
}

function updateBookHint() {
  const hint = $("#book-hint");
  if (!hint) return;
  const data = state.lastResult;
  if (!data) { hint.textContent = "先完成一次关联查询。"; return; }
  // 与真正建库用同一个集合（相关可见行），提示数量才不会和实际导入对不上。
  const visible = relatedVisibleRows();
  const { addresses, skippedExchange, skippedValidator, skippedPublic } =
    selectExportableAddresses(visible);
  const includeSeed = $("#book-include-seed").checked;
  const seedSkipped = includeSeed && seedIsPublicAddress(data);
  const count = addresses.length + (includeSeed && !seedSkipped ? 1 : 0);
  const hidden = (data.related || []).length - visible.length;
  const parts = [`按当前条件可导入 ${count} 个地址`];
  if (hidden > 0) parts.push(`另有 ${hidden} 个被层级/金额筛选隐藏`);
  if (skippedExchange || skippedValidator || skippedPublic) {
    parts.push(`已排除交易所 ${skippedExchange} 个、验证者 ${skippedValidator} 个、公共地址 ${skippedPublic} 个`);
  }
  parts.push(includeSeed ? "含发起地址" : "不含发起地址");
  if (seedSkipped) parts.push("发起地址本身是交易所或验证者，会被跳过");
  hint.textContent = `${parts.join("；")}。`;
}

/* 建库 / 导出前的条件确认。
   提交的是「当前结果表里可见的地址」，而可见集合受层级筛选、金额筛选、
   手动移除共同影响。这些条件在别处设置，点按钮时容易忘——尤其层级筛选
   是滚动才看到的控件。所以每次落库 / 导出前，把实际生效的条件和最终数量
   摆出来让人确认一次，避免"我以为全导进去了"。

   返回 null 表示用户取消；否则返回 { addresses, summary }。 */
function depthLabelOf(depth) {
  if (depth === null || depth === undefined || depth === "all") return "全部层级";
  return `仅 ${depth} 级`;
}

function describeCurrentFilters() {
  const lines = [];
  // 层级：建库跟随「关联地址」的层级筛选，导出跟随「导出层级」下拉。
  const relatedDepth = state.depthFilter === "all" ? null : state.depthFilter;
  lines.push(`层级：${depthLabelOf(relatedDepth)}`);
  const strengthFloor = STRENGTH_FLOOR[state.strengthFilter] || 0;
  lines.push(`强度：${strengthLabelOf(strengthFloor)}`);
  if (amountFilterActive()) {
    lines.push(
      `金额：${amountModeLabel()} ≥ ${number(amountMinValue())} TAO（低于此值的关联地址已隐藏）`
    );
  } else {
    lines.push("金额：不限");
  }
  if (state.removedAddresses.size) {
    lines.push(`已手动移除：${state.removedAddresses.size} 个地址（不会包含）`);
  }
  return lines;
}

function confirmScope({ title, rows, detail, confirmText, minBalance = 0 }) {
  const { addresses, skippedExchange, skippedValidator, skippedPublic, skippedLowBalance } =
    selectExportableAddresses(rows, minBalance);
  if (!addresses.length) return { addresses: [], confirmed: false, empty: true };

  const lines = [
    `${title}`,
    "",
    ...describeCurrentFilters().map((line) => `· ${line}`),
    "",
    `最终将包含 ${addresses.length} 个地址${detail ? `（${detail}）` : ""}`,
  ];
  const skipped = [];
  if (skippedExchange) skipped.push(`交易所 ${skippedExchange}`);
  if (skippedValidator) skipped.push(`验证者 ${skippedValidator}`);
  if (skippedPublic) skipped.push(`公共地址 ${skippedPublic}`);
  if (skippedLowBalance) skipped.push(`余额低于 ${number(minBalance)} TAO ${skippedLowBalance}`);
  if (skipped.length) {
    const total = skippedExchange + skippedValidator + skippedPublic + skippedLowBalance;
    lines.push(`已排除：${skipped.join("、")}（共 ${total} 个）`);
  }
  if (minBalance > 0) lines.push(`· 建库最低余额：≥ ${number(minBalance)} TAO（未获取的保留）`);
  lines.push("");
  lines.push("条件不对可以先取消，回到页面上调整筛选再操作。");

  return {
    addresses,
    confirmed: window.confirm(lines.join("\n")),
    empty: false,
  };
}

/* 导出前的条件确认。
   与建库的区别：导出走「导出层级」下拉，**不套用结果表的金额筛选**
   （导出的是完整记录，交给下游自己再筛）。这里如实说明，免得有人以为
   导出也会跟着金额筛选走。 */
function confirmExportScope({ title, rows, strengthFloor = 0 }) {
  const { addresses, skippedExchange, skippedValidator, skippedPublic } =
    selectExportableAddresses(rows);
  if (!addresses.length) return { rows: [], confirmed: false, empty: true };

  const lines = [
    title,
    "",
    "导出按「导出层级」与「导出强度」下拉，不含金额筛选、也不含手动移除。",
    `· 强度：${strengthLabelOf(strengthFloor)}`,
    "",
    `地址清单将包含 ${addresses.length} 个地址`,
  ];
  const skipped = [];
  if (skippedExchange) skipped.push(`交易所 ${skippedExchange}`);
  if (skippedValidator) skipped.push(`验证者 ${skippedValidator}`);
  if (skippedPublic) skipped.push(`公共地址 ${skippedPublic}`);
  if (skipped.length) {
    const total = skippedExchange + skippedValidator + skippedPublic;
    lines.push(`已从地址清单排除：${skipped.join("、")}（共 ${total} 个）`);
  }
  lines.push("");
  lines.push("条件不对可以先取消，改好「导出层级」再操作。");

  return {
    rows,
    confirmed: window.confirm(lines.join("\n")),
    empty: false,
  };
}

async function createBookFromResult() {
  if (!state.lastResult) { toast("先完成一次关联查询。", true); return; }
  const name = $("#book-name").value.trim();
  if (!name) { toast("请先填写地址库名称。", true); $("#book-name").focus(); return; }

  // 建库按「当前可见条件」走：层级筛选 + 金额筛选 + 手动移除。
  // 以前这里直接提交 related 全量，既忽略层级也忽略金额，用户按层级筛选后
  // 建库会莫名其妙把更深的地址也带进去。
  const rows = relatedVisibleRows();
  const minBalance = Number(String($("#import-balance-min")?.value ?? "").replace(/,/g, "").trim()) || 0;
  const scope = confirmScope({
    title: `按当前条件新建地址库「${name}」`,
    rows,
    minBalance,
    detail: $("#book-include-seed").checked ? "另有发起地址" : "",
  });
  if (scope.empty) {
    toast("当前筛选条件下没有可导入的地址；调整层级或金额筛选后再试。", true);
    return;
  }
  if (!scope.confirmed) return;

  const button = $("#create-book");
  button.disabled = true;
  button.textContent = "导入中…";
  try {
    const result = await api("/api/library/books", {
      method: "POST",
      body: JSON.stringify({
        name,
        seed: state.lastResult.seed || "",
        addresses: scope.addresses,
        include_seed: $("#book-include-seed").checked,
        category: $("#book-category").value,
      }),
    });
    const parts = [`新增 ${result.inserted} 个`];
    if (result.attached) parts.push(`补入已有记录 ${result.attached} 个`);
    if (result.already_in_book) parts.push(`本库已有 ${result.already_in_book} 个`);
    if (result.other_book) parts.push(`属于其他库 ${result.other_book} 个（保留原库）`);
    if (result.skipped_exchange) parts.push(`排除交易所 ${result.skipped_exchange} 个`);
    if (result.skipped_validator) parts.push(`排除验证者 ${result.skipped_validator} 个`);
    if (result.skipped_system) parts.push(`排除系统地址 ${result.skipped_system} 个`);
    toast(`地址库「${result.name}」已创建：${parts.join("，")}。可到“已知地址库”查看。`);
    $("#book-name").value = "";
    state.books = [];
    await loadLibrary().catch(() => {});
  } catch (error) {
    toast(`新建地址库失败：${error.message}`, true);
  } finally {
    button.disabled = false;
    button.textContent = "新建地址库并导入";
  }
}

async function syncCurrentResult(mode) {
  if (!state.lastResult) { toast("先完成一次关联查询。", true); return; }
  if (!state.library.length) {
    await loadLibrary().catch(() => {});
    fillSyncGroupSelect();
    state.syncTargetTouched = false;
    applyDefaultSyncGroup(true);
  }
  const target = $("#sync-label-group").value;
  const { label, book } = syncTargetPayload(target, $("#sync-label").value);

  // 同步按「当前可见条件」走：层级 + 强度 + 金额 + 手动移除/剪枝，并剔除
  // 已确认交易所、验证者、公共地址——与建库、导出同一口径。
  //
  // 以前这里直接提交 state.lastResult.related 全量：用户把结果表筛到「1 级 +
  // 强以上」看见 8 条，点同步却把 66 条全灌进地址库，数量对不上还没法解释，
  // 更麻烦的是把被筛掉的弱关联也一起归了库，之后要一条条删。
  const visible = relatedVisibleRows();
  const { addresses, skippedExchange, skippedValidator, skippedPublic } =
    selectExportableAddresses(visible);
  if (!addresses.length) {
    toast("当前筛选条件下没有可同步的地址；调整层级、强度或金额后再试。", true);
    return;
  }

  const total = (state.lastResult.related || []).length;
  const hidden = total - visible.length;
  const targetName = book || label || "新建标签组";
  const lines = [
    mode === "matched" ? "同步命中地址 + 发起地址" : "同步关联地址 + 发起地址",
    `目标：${targetName}`,
    "",
    ...describeCurrentFilters().map((line) => `· ${line}`),
    "",
    `本次同步 ${addresses.length} 个关联地址 + 发起地址`,
  ];
  if (hidden > 0) {
    lines.push(`另有 ${hidden} 个关联地址不在当前筛选条件内，不会同步`);
    lines.push("（要全部同步，请先把层级/强度筛选改回「全部」再点同步）");
  }
  const excluded = skippedExchange + skippedValidator + skippedPublic;
  if (excluded) {
    const parts = [];
    if (skippedExchange) parts.push(`交易所 ${skippedExchange}`);
    if (skippedValidator) parts.push(`验证者 ${skippedValidator}`);
    if (skippedPublic) parts.push(`公共地址 ${skippedPublic}`);
    lines.push(`已排除：${parts.join("、")}（共 ${excluded} 个）`);
  }
  lines.push("");
  lines.push("条件不对可以先取消，回页面上调整筛选再操作。");
  if (!window.confirm(lines.join("\n"))) return;

  const button = mode === "matched" ? $("#sync-matched") : $("#sync-all");
  button.disabled = true;
  try {
    const result = await syncAddresses({
      seed: state.lastResult.seed,
      related: addresses,
      mode,
      category: $("#sync-category").value,
      label,
      book,
    });
    const groupName = result.book || result.label || label;
    toast(`已合并进「${groupName}」：${syncSummary(result)}。`);
    await loadLibrary();
  } catch (error) {
    toast(`同步失败：${error.message}`, true);
  } finally {
    button.disabled = mode === "matched" && !(state.lastResult?.library_matches || []).length;
  }
}

async function syncHistoryRecord(id) {
  try {
    const data = await api(`/api/relations/history/${id}`);
    if (!data.result) { toast("这条记录没有可同步的地址。", true); return; }
    const category = $("#history-sync-category")?.value || "其他";
    const { label, book } = syncTargetPayload($("#history-sync-group")?.value || "__new__", "");
    const result = await syncAddresses({
      seed: data.result.seed,
      related: data.result.related,
      category,
      label,
      book,
    });
    const groupName = result.book || result.label || label;
    toast(`历史记录 #${id} 已合并进「${groupName}」：${syncSummary(result)}。`);
    await loadHistory(state.history.offset);
    await loadLibrary();
  } catch (error) {
    toast(`同步失败：${error.message}`, true);
  }
}

document.querySelectorAll("[data-nav]").forEach((button) => button.addEventListener("click", () => navigate(button.dataset.nav)));
const savedTheme = (() => {
  try {
    const saved = localStorage.getItem("wallet-link-theme");
    if (["system", "warm", "darkgray"].includes(saved)) return saved;
    if (!saved && localStorage.getItem("wallet-link-eye-mode") === "on") return "warm";
    return "system";
  }
  catch (_) {
    return ({ eye: "warm", darkgray: "darkgray" })[document.documentElement.dataset.theme] || "system";
  }
})();
setTheme(savedTheme, false);
$("#theme-select").addEventListener("change", (event) => setTheme(event.target.value));
$("#save-taostats-keys").addEventListener("click", (event) => saveKeyPool(event.currentTarget));
$("#keypool-add").addEventListener("click", addKeyPoolEntry);
$("#save-rate-limit").addEventListener("click", (event) => saveRateLimit(event.currentTarget));
$("#rate-per-minute").addEventListener("keydown", (event) => {
  if (event.key === "Enter") saveRateLimit($("#save-rate-limit"));
});
$("#keypool-new-key").addEventListener("keydown", (event) => {
  if (event.key === "Enter") addKeyPoolEntry();
});
$("#toggle-api-key").addEventListener("click", () => setApiKeyFolded(state.apiKeyBodyOpen));
$("#run-scan").addEventListener("click", () => runRelations(false));
$("#query-seed-profile")?.addEventListener("click", querySeedProfileOnly);
$("#shorts-query")?.addEventListener("click", queryShortsQuote);
$("#shorts-amount")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") queryShortsQuote();
});
$("#shorts-netuid")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") queryShortsQuote();
});
// 远程面板折叠/展开（状态记在 localStorage，见 setRemoteFolded）。
// 「你的名字」：输入即存（不需要"保存"按钮，改完立刻生效）。
// 说明：这个名字只决定"查询记录归谁看"，不是权限；地址库仍全机共享。
const clientNameInput = $("#client-name");
if (clientNameInput) {
  clientNameInput.addEventListener("input", () => {
    setClientName(clientNameInput.value);
  });
  clientNameInput.addEventListener("blur", () => {
    const saved = setClientName(clientNameInput.value);
    if (saved) toast(`已记住：之后你的查询记录只有你能看到。`, false);
  });
}

$("#remote-toggle").addEventListener("click", () => {
  const body = $("#remote-body");
  if (!body) return;
  setRemoteFolded(!body.classList.contains("hidden"));
});
// 保存阈值：按钮 + 回车，跟 API key 那套交互一致。
$("#save-thresholds").addEventListener("click", saveScanThresholds);
["#min-edge", "#min-total", "#min-direct"].forEach((selector) => {
  const input = $(selector);
  if (!input) return;
  input.addEventListener("input", syncThresholdSaveState);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") saveScanThresholds();
  });
});
$("#depth").addEventListener("change", () => {
  const chosen = Number($("#depth").value) || state.defaultDepth;
  // 4 级以上浅层分支会多出很多，提示一下这两个门槛通常要一起抬。
  if (chosen >= 4) {
    toast(`层级已设为 ${chosen} 级：深层多为零星小额往来，建议把「单边最低 / 累计最低 TAO」一起抬高（如 10 / 50），点「保存阈值」下次自动填回。`);
  }
});
$("#copy-seed-address").addEventListener("click", (event) => {
  const full = $("#seed-result-address").dataset.full || "";
  copyAddress(full, event.currentTarget);
});
SIDE_SEED_NARROW.addEventListener("change", placeSideSeed);
placeSideSeed();
$("#run-diagnose").addEventListener("click", runDiagnose);
/* 按本地数据重算关联（不调 API）。「刷新结果」按钮和「恢复干扰地址」都用它。 */
function recomputeLocally({ silent = false } = {}) {
  if (!state.lastResult) return;
  const { pruned, prunedByRole, kept } = rebuildRelationsLocally();
  state.removedAddresses.clear(); // 已固化成"剔除"，不再反复扣减
  state.page = 1;
  refreshRelatedTable();
  updateRefreshButton();
  if (silent) return;
  const byRole = Number(prunedByRole) || 0;
  if (pruned > 0) {
    toast(`已按本地数据重算：剔除 ${pruned} 个无效关联（已移除的、只经由它们连通的${byRole ? `、以及穿过交易所/验证者/公共地址的 ${byRole} 个` : ""}），保留 ${kept} 个。未调用 API。`, false);
  } else {
    toast(`已按本地数据重算，${kept} 个关联地址均有效。未调用 API。`, false);
  }
}

$("#refresh-result").addEventListener("click", () => {
  if (!state.lastResult) {
    toast("还没有查询结果；先输入起始地址点「扫描关联」。", true);
    return;
  }
  // 本地重算，不重新调 API：刷新结果的目的是"剔掉已移除的地址、以及只经由
  // 它们连通的线索"，这件事用结果里已有的 edges 就能算完。以前这里跑
  // runRelations(true)，等于每次点刷新都重查一遍，慢且白烧额度。
  // 真要看最新链上数据，请点「扫描关联」重新查询。
  recomputeLocally();
});
$("#cancel-job").addEventListener("click", cancelActiveJob);
/* 已移除（干扰地址）小条：展开/收起、恢复、清空。 */
$("#removed-toggle").addEventListener("click", () => {
  const list = $("#removed-list");
  const actions = $("#removed-actions");
  const open = list.classList.contains("hidden");
  list.classList.toggle("hidden", !open);
  actions.classList.toggle("hidden", !open);
  $("#removed-toggle").textContent = open ? "收起" : "查看";
  if (open) renderRemovedList();
});
$("#removed-clear").addEventListener("click", clearRemovedRelations);
// 恢复按钮是动态渲染的，用事件委托。
$("#removed-list").addEventListener("click", (event) => {
  const button = event.target.closest("[data-restore-removed]");
  if (button) restoreRemoved(button.dataset.restoreRemoved);
});
/* 四个过滤勾选框：勾上/取消立即在本地隐藏或恢复，不用重查。
   以前它们只在发起查询时被读取，没有 change 监听——勾了看不到任何变化，
   像是"点了没反应"。 */
["#filter-exchanges", "#filter-validators", "#filter-publics"].forEach((selector) => {
  const box = $(selector);
  if (!box) return;
  box.addEventListener("change", () => {
    if (!state.lastResult) {
      toast("过滤器会在下次扫描时生效；先完成一次关联查询。", false);
      return;
    }
    const { hidden, shown } = applyLocalFilters();
    state.page = 1;
    refreshRelatedTable();
    if (hidden && shown) {
      toast(`已隐藏 ${hidden} 个、恢复 ${shown} 个。要连下游一起消失，请重新「扫描关联」。`, false);
    } else if (hidden) {
      toast(`已在本地隐藏 ${hidden} 个地址。要连它们下游一起消失，请重新「扫描关联」。`, false);
    } else if (shown) {
      toast(`已恢复显示 ${shown} 个地址。`, false);
    } else {
      toast("当前结果里没有需要隐藏的地址。", false);
    }
  });
});

$("#taostats-source").addEventListener("change", () => {
  $("#multi-round").disabled = !$("#taostats-source").checked;
});
$("#multi-round").disabled = !$("#taostats-source").checked;
function updateRoundHint() {
  const rounds = Math.min(100, Math.max(1, Number($("#max-rounds").value) || 5));
  $("#round-hint").textContent = `≈ ${rounds * 5} 次请求`;
}
$("#max-rounds").addEventListener("input", updateRoundHint);
$("#max-rounds").addEventListener("change", () => {
  $("#max-rounds").value = Math.min(100, Math.max(1, Number($("#max-rounds").value) || 5));
  updateRoundHint();
});
updateRoundHint();
$("#related-depth-filter").addEventListener("change", (event) => {
  state.depthFilter = event.target.value;
  refreshRelatedTable();
});
// 强度筛选：与层级筛选同口径，只重排当前表格（不重新查询）。
$("#related-strength-filter").addEventListener("change", (event) => {
  state.strengthFilter = event.target.value || "all";
  state.page = 1;
  refreshRelatedTable();
});
// 金额筛选：改方式或阈值都只重排当前表格（局部刷新，不重新查询）。
$("#related-amount-mode").addEventListener("change", (event) => {
  state.amountFilter.mode = event.target.value;
  // 从「不限」切到具体口径时，把焦点给阈值输入框，省一次点击。
  if (state.amountFilter.mode !== "off" && amountMinValue() <= 0) $("#related-amount-min")?.focus();
  saveAmountFilter();
  syncAmountFilterControls();
  state.page = 1;
  refreshRelatedTable();
});
let amountInputTimer = 0;
$("#related-amount-min").addEventListener("input", (event) => {
  state.amountFilter.min = event.target.value;
  if (state.amountFilter.mode === "off" && amountMinValue() > 0) {
    // 只填数字、没选口径时默认按“流入或流出”筛，避免填了却没反应。
    state.amountFilter.mode = "either";
    $("#related-amount-mode").value = "either";
  }
  saveAmountFilter();
  syncAmountFilterControls();
  window.clearTimeout(amountInputTimer);
  amountInputTimer = window.setTimeout(() => {
    state.page = 1;
    refreshRelatedTable();
  }, 250);
});
let balanceInputTimer = 0;
$("#related-balance-min")?.addEventListener("input", (event) => {
  state.balanceFilterMin = event.target.value;
  saveBalanceFilter();
  window.clearTimeout(balanceInputTimer);
  balanceInputTimer = window.setTimeout(() => {
    state.page = 1;
    refreshRelatedTable();
  }, 250);
});
$("#related-amount-reset").addEventListener("click", () => {
  state.amountFilter = { mode: "off", min: "" };
  saveAmountFilter();
  syncAmountFilterControls();
  state.page = 1;
  refreshRelatedTable();
  toast("已清除金额筛选，显示全部关联地址。");
});
$("#scan-latest").addEventListener("click", () => scanBlocks(false));
$("#scan-advance").addEventListener("click", () => scanBlocks(true));
$("#add-address").addEventListener("click", addAddress);
$("#choose-file").addEventListener("click", () => $("#library-file").click());

/* -- 导入弹窗的事件绑定 --------------------------------------------------
   换库/换分类都要重新预检：库变了，「其中多少条已存在」就变了。 */
$("#import-cancel").addEventListener("click", closeImportDialog);
$("#import-cancel-x").addEventListener("click", closeImportDialog);
$("#import-confirm").addEventListener("click", confirmImport);
// 点遮罩空白处关闭（点弹窗内容不关）。
$("#import-dialog").addEventListener("click", (event) => {
  if (event.target.id === "import-dialog") closeImportDialog();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("#import-dialog").classList.contains("hidden")) {
    closeImportDialog();
  }
});
$("#import-mode-existing").addEventListener("change", () => {
  syncImportModeUI();
  void runImportPreview();
});
$("#import-mode-new").addEventListener("change", () => {
  syncImportModeUI();
  void runImportPreview();
});
$("#import-book-select").addEventListener("change", () => void runImportPreview());
// 库名是手动输入的，防抖后再预检（不要每敲一个字就打一次接口）。
let importNameTimer = 0;
$("#import-book-name").addEventListener("input", () => {
  clearTimeout(importNameTimer);
  importNameTimer = setTimeout(() => void runImportPreview(), 400);
});
$("#library-file").addEventListener("change", (event) => {
  // 选了文件先弹窗确认导到哪个库，不再直接导入。
  if (event.target.files[0]) openImportDialog(event.target.files[0]);
});
$("#sync-exchanges").addEventListener("click", syncExchangeLibrary);
$("#sync-subnet-owners").addEventListener("click", syncSubnetOwnerLibrary);
$("#sync-validators").addEventListener("click", syncValidatorLibrary);
$("#reconcile-history").addEventListener("click", reconcileHistory);
$("#watch-save").addEventListener("click", saveWatchConfig);
$("#watch-logs-toggle").addEventListener("click", toggleWatchLogs);
$("#watch-log-filter").addEventListener("change", loadWatchLogs);
$("#export-library-all").addEventListener("click", () => exportLibrary("all"));
$("#export-library-selected").addEventListener("click", () => exportLibrary("selected"));
document.addEventListener("click", (event) => {
  // key 池：停用/启用只改前端列表，点「保存全部 key」才真正落库。
  const keyToggle = event.target.closest("[data-keypool-toggle]");
  if (keyToggle) {
    const index = Number(keyToggle.dataset.keypoolToggle);
    if (Number.isInteger(index) && index >= 0 && index < state.keyPool.length) {
      const item = state.keyPool[index];
      item.disabled = !item.disabled;
      item.disabled_reason = item.disabled ? "手动停用" : "";
      renderKeyPool();
    }
    return;
  }
  // key 池：移除某一行只改前端列表，点「保存全部 key」才真正落库。
  const keyRemove = event.target.closest("[data-keypool-remove]");
  if (keyRemove) {
    const index = Number(keyRemove.dataset.keypoolRemove);
    if (Number.isInteger(index) && index >= 0 && index < state.keyPool.length) {
      state.keyPool.splice(index, 1);
      renderKeyPool();
    }
    return;
  }
  // 地址库组内分页：只翻这一组，其它组与折叠状态不变。
  const libraryPageButton = event.target.closest("[data-library-page]");
  if (libraryPageButton) {
    const pager = libraryPageButton.closest("[data-library-pager]");
    if (pager) {
      turnLibraryPage(libraryPageButton.dataset.libraryPage, pager.dataset.libraryPager);
    }
    return;
  }
  const revokeButton = event.target.closest("[data-revoke-import]");
  if (revokeButton) {
    revokeWatchImport(Number(revokeButton.dataset.revokeImport));
    return;
  }
  const markRoleButton = event.target.closest("[data-revoke-and-mark]");
  if (markRoleButton) {
    revokeAndMarkWatchImport(
      Number(markRoleButton.dataset.revokeAndMark),
      markRoleButton.dataset.markRole,
      markRoleButton.dataset.markAddress || "",
    );
    return;
  }
  const logToggle = event.target.closest("[data-watch-log-toggle]");
  if (logToggle) {
    toggleWatchLogDetail(logToggle.dataset.watchLogToggle, logToggle);
    return;
  }
  const button = event.target.closest("[data-save-relation-note]");
  if (button) saveRelationNote(button);
  const exchangeButton = event.target.closest("[data-exchange-decision]");
  if (exchangeButton) decideExchange(exchangeButton.dataset.address, exchangeButton.dataset.exchangeDecision, exchangeButton);
  const publicButton = event.target.closest("[data-public-decision]");
  if (publicButton) decidePublic(publicButton.dataset.address, publicButton.dataset.publicDecision, publicButton);
  const validatorButton = event.target.closest("[data-validator-decision]");
  if (validatorButton) decideValidator(validatorButton.dataset.address, validatorButton.dataset.validatorDecision, validatorButton);
  const copyButton = event.target.closest("[data-copy-address]");
  if (copyButton) copyAddress(copyButton.dataset.copyAddress, copyButton);
  // 顶部远程面板的复制按钮：复制的是地址或口令，不是地址库里的 SS58。
  const accessCopy = event.target.closest("[data-copy-value]");
  if (accessCopy) copyAddress(accessCopy.dataset.copyValue, accessCopy);
  const pathToggle = event.target.closest("[data-path-toggle]");
  if (pathToggle) togglePathDetail(pathToggle.dataset.pathToggle);
  const sortStrength = event.target.closest("[data-sort-strength]");
  if (sortStrength) {
    // 三态循环：默认 → 高到低 → 低到高 → 默认。与余额排序互斥。
    state.strengthSort = state.strengthSort === null ? "desc" : state.strengthSort === "desc" ? "asc" : null;
    if (state.strengthSort) state.balanceSort = null;
    state.page = 1;
    refreshRelatedTable();
    const label = state.strengthSort === "desc" ? "已按关联强度从高到低排序"
      : state.strengthSort === "asc" ? "已按关联强度从低到高排序"
      : "已恢复默认顺序";
    toast(label, false);
  }
  const sortBalance = event.target.closest("[data-sort-balance]");
  if (sortBalance) {
    // 三态循环：默认 → 高到低 → 低到高 → 默认；未获取的地址始终排最后。
    state.balanceSort = state.balanceSort === null ? "desc" : state.balanceSort === "desc" ? "asc" : null;
    if (state.balanceSort) state.strengthSort = null;
    state.page = 1;
    refreshRelatedTable();
    const label = state.balanceSort === "desc" ? "已按余额从高到低排序（未获取排末尾）"
      : state.balanceSort === "asc" ? "已按余额从低到高排序（未获取排末尾）"
      : "已恢复默认顺序";
    toast(label, false);
  }
  const pageJump = event.target.closest("[data-page-jump]");
  if (pageJump) gotoRelatedPage(pageJump.dataset.pageJump);
  const removeRelationButton = event.target.closest("[data-remove-relation]");
  if (removeRelationButton) removeRelation(removeRelationButton.dataset.removeRelation);
  const historyView = event.target.closest("[data-history-view]");
  if (historyView) viewHistoryRecord(historyView.dataset.historyView, historyView);
  const historyExport = event.target.closest("[data-history-export]");
  if (historyExport) exportHistoryRecord(historyExport.dataset.historyId, historyExport.dataset.historyExport);
  const historySync = event.target.closest("[data-history-sync]");
  if (historySync) syncHistoryRecord(historySync.dataset.historySync);
  const historyDelete = event.target.closest("[data-history-delete]");
  if (historyDelete) deleteHistoryRecord(historyDelete.dataset.historyDelete);
  const adopt = event.target.closest("[data-note-only-adopt]");
  if (adopt) adoptNoteOnlyRows(adopt.dataset.noteOnlyAdopt, adopt);
  const bookView = event.target.closest("[data-book-view]");
  if (bookView) selectBook(bookView.dataset.bookView);
  const bookExport = event.target.closest("[data-book-export]");
  if (bookExport) exportBook(bookExport.dataset.bookName, bookExport.dataset.bookExport);
  const bookDissolve = event.target.closest("[data-book-dissolve]");
  if (bookDissolve) dissolveBook(bookDissolve.dataset.bookDissolve);
  const libraryToggle = event.target.closest("[data-library-toggle]");
  if (libraryToggle) {
    const groupId = libraryToggle.dataset.libraryToggle;
    const expanded = libraryToggle.getAttribute("aria-expanded") === "true";
    libraryToggle.setAttribute("aria-expanded", String(!expanded));
    if (expanded) state.libraryGroupsOpen.delete(groupId);
    else state.libraryGroupsOpen.add(groupId);
    const details = document.querySelector(`[data-library-details="${groupId}"]`);
    if (details) details.classList.toggle("hidden", expanded);
  }
  const editGroupCategoriesButton = event.target.closest("[data-edit-group-categories]");
  if (editGroupCategoriesButton) {
    state.groupCategory = {
      kind: editGroupCategoriesButton.dataset.groupKind,
      name: editGroupCategoriesButton.dataset.groupName,
    };
    state.groupRename = null;
    renderLibraryList();
  }
  const renameGroupButton = event.target.closest("[data-rename-group]");
  if (renameGroupButton) {
    startGroupRename(
      renameGroupButton.dataset.groupKind,
      renameGroupButton.dataset.groupName,
    );
  }
  const saveGroupRenameButton = event.target.closest("[data-save-group-rename]");
  if (saveGroupRenameButton) saveGroupRename(saveGroupRenameButton);
  const cancelGroupRenameButton = event.target.closest("[data-cancel-group-rename]");
  if (cancelGroupRenameButton) {
    state.groupRename = null;
    renderLibraryList();
  }
  const cancelGroupCategoriesButton = event.target.closest("[data-cancel-group-categories]");
  if (cancelGroupCategoriesButton) {
    state.groupCategory = null;
    renderLibraryList();
  }
  const saveGroupCategoriesButton = event.target.closest("[data-save-group-categories]");
  if (saveGroupCategoriesButton) saveGroupCategories(saveGroupCategoriesButton);
  const groupAddButton = event.target.closest("[data-group-add]");
  if (groupAddButton) {
    state.groupAdd = {
      kind: groupAddButton.dataset.groupKind,
      name: groupAddButton.dataset.groupName,
    };
    renderLibraryList();
    const input = document.querySelector("[data-group-add-input]");
    if (input) input.focus();
  }
  const cancelGroupAddButton = event.target.closest("[data-cancel-group-add]");
  if (cancelGroupAddButton) {
    state.groupAdd = null;
    renderLibraryList();
  }
  const saveGroupAddButton = event.target.closest("[data-save-group-add]");
  if (saveGroupAddButton) saveGroupAdd(saveGroupAddButton);
  const mergeCancelButton = event.target.closest("[data-merge-cancel]");
  if (mergeCancelButton) {
    state.merge.open = false;
    renderMergePanel();
  }
  const mergeApplyButton = event.target.closest("[data-merge-apply]");
  if (mergeApplyButton) applyMerge(mergeApplyButton);
  const deleteAddressButton = event.target.closest("[data-delete-address]");
  if (deleteAddressButton) deleteLibraryAddress(deleteAddressButton.dataset.deleteAddress);
  const libraryNoteButton = event.target.closest("[data-save-library-note]");
  if (libraryNoteButton) saveLibraryNote(libraryNoteButton.dataset.saveLibraryNote, libraryNoteButton);
  const libraryExchangeButton = event.target.closest("[data-library-exchange-decision]");
  if (libraryExchangeButton) decideLibraryExchange(libraryExchangeButton);
  const categoryDelete = event.target.closest("[data-category-delete]");
  if (categoryDelete) deleteCategory(categoryDelete.dataset.categoryDelete);
});
document.addEventListener("change", (event) => {
  if (event.target.matches("[data-library-select]")) {
    const id = String(event.target.value);
    if (event.target.checked) state.librarySelection.add(id);
    else state.librarySelection.delete(id);
    updateLibrarySelection();
  }
  if (event.target.matches("[data-group-select]")) {
    // 组内全选：按整组（含其它分页）生效，不只是当前页能看见的行。
    const groupId = event.target.dataset.groupSelect;
    const ids = state.libraryGroupIndex.get(groupId) || [];
    const locked = new Set(
      (state.library || []).filter((row) => row.builtin_locked).map((row) => String(row.id))
    );
    ids.forEach((id) => {
      if (locked.has(id)) return;
      if (event.target.checked) state.librarySelection.add(id);
      else state.librarySelection.delete(id);
    });
    // 当前页的复选框直接同步，省一次整表重绘。
    const container = document.querySelector(`[data-library-details="${groupId}"]`);
    if (container) {
      container.querySelectorAll("[data-library-select]:not(:disabled)").forEach((checkbox) => {
        checkbox.checked = event.target.checked;
      });
    }
    updateLibrarySelection();
  }
  if (event.target.matches("[data-merge-pick]")) {
    // 勾选变化只刷新汇总与“沿用组名”候选，不重建面板（避免输入框失焦）。
    const key = event.target.dataset.mergePick;
    if (event.target.checked) state.merge.picked.add(key);
    else state.merge.picked.delete(key);
    refreshMergePanelState();
  }
  if (event.target.matches('input[name="merge-mode"]')) {
    state.merge.mode = event.target.value;
    const nameInput = document.querySelector("[data-merge-name]");
    const inheritSelect = document.querySelector("[data-merge-inherit]");
    if (nameInput) nameInput.disabled = state.merge.mode === "inherit";
    if (inheritSelect) inheritSelect.disabled = state.merge.mode !== "inherit" || mergePickedGroups().length === 0;
    refreshMergePanelState();
  }
  if (event.target.matches("[data-merge-inherit]")) {
    state.merge.inheritName = event.target.value;
  }
  if (event.target.id === "related-page-size") setRelatedPageSize(event.target.value);
  if (event.target.id === "related-page-input") gotoRelatedPage(event.target.value);
});
document.addEventListener("input", (event) => {
  // 合并面板重渲染会重建 DOM，名字先记在 state 里，勾选组时不会丢。
  if (event.target.matches("[data-merge-name]")) {
    state.merge.target = event.target.value;
  }
});
document.addEventListener("keydown", (event) => {
  if (event.target.matches("[data-group-rename-input]")) {
    if (event.key === "Enter") {
      event.preventDefault();
      const save = document.querySelector("[data-save-group-rename]");
      if (save) saveGroupRename(save);
    } else if (event.key === "Escape") {
      event.preventDefault();
      state.groupRename = null;
      renderLibraryList();
    }
    return;
  }
  if (event.target.id !== "related-page-input") return;
  if (event.key !== "Enter") return;
  event.preventDefault();
  gotoRelatedPage(event.target.value);
});
const selectAllAddresses = $("#select-all-addresses");
if (selectAllAddresses) selectAllAddresses.addEventListener("change", () => {
  state.librarySelection.clear();
  if (selectAllAddresses.checked) {
    (state.library || [])
      .filter((row) => !row.builtin_locked)
      .forEach((row) => state.librarySelection.add(String(row.id)));
  }
  document.querySelectorAll("[data-library-select]:not(:disabled)").forEach((checkbox) => {
    checkbox.checked = selectAllAddresses.checked;
  });
  renderLibraryList();
});
$("#sync-all").addEventListener("click", () => syncCurrentResult("all"));
$("#sync-label-group").addEventListener("change", () => {
  state.syncTargetTouched = true;
  updateSyncNewLabelRow();
  updateSyncHint();
  syncCategoryForTarget();
});
const undoImportButton = $("#undo-last-import");
if (undoImportButton) undoImportButton.addEventListener("click", () => undoLastImport(undoImportButton));
const reinstallSeedButton = $("#reinstall-seed-books");
if (reinstallSeedButton) reinstallSeedButton.addEventListener("click", () => reinstallSeedBooks(reinstallSeedButton));
const tidyLibraryButton = $("#tidy-library");
if (tidyLibraryButton) tidyLibraryButton.addEventListener("click", () => tidyLibrary(tidyLibraryButton));
const mergeGroupsButton = $("#merge-groups");
if (mergeGroupsButton) mergeGroupsButton.addEventListener("click", toggleMergePanel);
$("#sync-matched").addEventListener("click", () => syncCurrentResult("matched"));
$("#create-book").addEventListener("click", createBookFromResult);
$("#book-include-seed").addEventListener("change", updateBookHint);
$("#book-category").addEventListener("change", () => {
  if ($("#book-category").value === NEW_CATEGORY) promptNewCategory($("#book-category"));
  else updateBookHint();
});
document.querySelectorAll("[data-category-select]").forEach((select) => {
  if (select.id === "book-category") return;
  select.addEventListener("change", () => {
    if (select.value === NEW_CATEGORY) promptNewCategory(select);
  });
});
$("#add-category").addEventListener("click", addCategoryFromPanel);
$("#new-category-name").addEventListener("keydown", (event) => {
  if (event.key === "Enter") addCategoryFromPanel();
});
$("#book-name").addEventListener("keydown", (event) => {
  if (event.key === "Enter") createBookFromResult();
});
$("#book-search").addEventListener("input", (event) => {
  state.bookSearch = event.target.value;
  renderBooks();
});
$("#book-filter").addEventListener("change", (event) => selectBook(event.target.value));
$("#library-role-filter").addEventListener("change", (event) => selectLibraryRole(event.target.value));
$("#library-search").addEventListener("input", (event) => setLibrarySearch(event.target.value));
$("#run-interlink").addEventListener("click", runInterlink);
$("#interlink-mode").addEventListener("change", syncInterlinkMode);
syncInterlinkMode();
$("#refresh-history").addEventListener("click", () => loadHistory(state.history.offset));
$("#clear-history").addEventListener("click", clearHistory);
$("#history-prev").addEventListener("click", () => loadHistory(Math.max(0, state.history.offset - HISTORY_PAGE_SIZE)));
$("#history-next").addEventListener("click", () => loadHistory(state.history.offset + HISTORY_PAGE_SIZE));
$("#start-backfill").addEventListener("click", runBackfill);
$("#stop-backfill").addEventListener("click", () => {
  if (!backfill.running) return;
  backfill.stop = true;
  $("#stop-backfill").disabled = true;
  renderBackfillProgress("正在停止：当前地址查询结束后就不再继续。");
});
$("#delete-selected").addEventListener("click", async () => {
  const ids = [...state.librarySelection]
    .map((value) => Number(value))
    .filter((id) => Number.isInteger(id) && id > 0);
  if (!ids.length) return;
  const summary = selectionSummary(ids);
  const text = [
    `确定删除选中的 ${ids.length} 条地址？`,
    "",
    ...(summary.groups ? [`涉及 ${summary.groups} 个组：`, ...summary.lines, ""] : []),
    "批量删除不可撤回（只有「解散地址库」能撤回），建议先导出 TXT/CSV 备份。",
  ].join("\n");
  if (!window.confirm(text)) return;
  try {
    const result = await api("/api/library", {
      method: "DELETE",
      body: JSON.stringify({ ids }),
    });
    state.librarySelection.clear();
    await loadLibrary();
    toast(`已批量删除 ${result.deleted} 条记录。`);
  } catch (error) { toast(error.message, true); }
});
// 导出层级："all" 或 "1"/"2"/"3"（与结果表“层级筛选”口径一致，按地址首次被发现的层级算）。
function exportDepth() {
  const value = $("#export-depth") ? $("#export-depth").value : "all";
  return value === "all" ? null : Number(value);
}

// 导出强度门槛：与结果区的强度筛选同一套等级，但用独立控件，
// 因为「导出层级」本来就是独立下拉，强度也要能单独定。
function exportStrengthFloor() {
  const value = $("#export-strength") ? $("#export-strength").value : "all";
  return STRENGTH_FLOOR[value] || 0;
}

function strengthLabelOf(floor) {
  if (floor >= 3) return "强及以上";
  if (floor >= 2) return "中及以上";
  if (floor >= 1) return "含弱";
  return "全部强度";
}

function depthTag(depth) {
  return depth ? `-d${depth}` : "";
}

$("#export-json").addEventListener("click", () => {
  if (!state.lastResult) { toast("先完成一次关联扫描。", true); return; }
  const depth = exportDepth();
  // JSON 也走一次条件确认：导出层级用的是「导出层级」下拉，和结果表的层级
  // 筛选是两个控件，不确认极易导错范围。
  const strengthFloorJson = exportStrengthFloor();
  const depthRows = (state.lastResult.related || []).filter(
    (row) =>
      (depth === null || String(row.depth) === String(depth)) &&
      rowPassesStrengthFilter(row, strengthFloorJson)
  );
  const jsonScope = confirmExportScope({
    title: `导出 JSON（层级：${depthLabelOf(depth)}｜强度：${strengthLabelOf(strengthFloorJson)}）`,
    rows: depthRows,
    strengthFloor: strengthFloorJson,
  });
  if (jsonScope.empty) {
    toast(`没有 ${depth === null ? "" : `${depth} 级`}关联地址可导出；可把导出层级改回「全部层级」。`, true);
    return;
  }
  if (!jsonScope.confirmed) return;
  const rows = jsonScope.rows;
  const exportData = {
    seed: state.lastResult.seed,
    max_depth: state.lastResult.max_depth,
    data_source: state.lastResult.data_source,
    coverage: state.lastResult.coverage,
    data_cutoff_block: state.lastResult.data_cutoff_block,
    seed_balance_tao: state.lastResult.seed_balance_tao,
    policy: state.lastResult.policy,
    export_depth: depth === null ? "all" : depth,
    export_strength: strengthLabelOf(strengthFloorJson),
    related: rows.map((row) => ({
      address: row.address,
      depth: row.depth,
      incoming_tao: row.incoming_tao,
      outgoing_tao: row.outgoing_tao,
      total_tao: row.total_tao,
      balance_tao: row.balance_tao,
      match: row.match,
      library_label: row.library_label,
      library_category: row.library_category,
      stake_transfer_count: row.stake_transfer_count || 0,
    })),
    warnings: state.lastResult.warnings,
    limitations: state.lastResult.limitations,
  };
  const blob = new Blob([JSON.stringify(exportData, null, 2)], { type: "application/json;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `bittensor-link-${String(state.lastResult.seed || "").slice(0, 8)}${depthTag(depth)}-${Date.now()}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
  toast(depth === null
    ? "已导出全部层级关联地址 JSON。"
    : `已导出 ${rows.length} 个 ${depth} 级关联地址 JSON。`);
});
// 纯函数：从关联结果里挑出可导出的地址。地址库中已确认的交易所地址和
// 验证者地址不导出，避免把公共地址当成待跟进钱包继续扩散。
function selectExportableAddresses(rows, minBalance = 0) {
  const keep = [];
  const seen = new Set();
  let skippedExchange = 0;
  let skippedValidator = 0;
  let skippedPublic = 0;
  let skippedLowBalance = 0;
  for (const row of rows || []) {
    // 交易所/验证者/公共地址身份可能在多分类里（官方名单追加的 EXCHANGE），按全集判断。
    const names = [row.library_category, ...(row.library_categories || [])]
      .map((value) => String(value || "").toUpperCase());
    if (names.includes("EXCHANGE") && row.exchange_confirmed && !row.exchange_rejected) {
      skippedExchange += 1;
      continue;
    }
    if (names.includes("VALIDATOR")) {
      skippedValidator += 1;
      continue;
    }
    // 公共地址是“查到即截止”的关联终点，不导出、也不进用户新建库。
    if (names.includes("PUBLIC")) {
      skippedPublic += 1;
      continue;
    }
    if (!row.address || seen.has(row.address)) continue;
    // 建库专用的最低余额阈值：低于阈值的低价值地址不导入；
    // 余额未获取（null）保留，避免查询失败时误删真实关联。
    const threshold = Number(minBalance) || 0;
    if (threshold > 0) {
      const value = balanceValueOf(row);
      if (value !== null && value < threshold) {
        skippedLowBalance += 1;
        continue;
      }
    }
    seen.add(row.address);
    keep.push(row.address);
  }
  return { addresses: keep, skippedExchange, skippedValidator, skippedPublic, skippedLowBalance };
}

$("#export-addresses").addEventListener("click", () => {
  if (!state.lastResult) { toast("先完成一次关联扫描。", true); return; }
  const depth = exportDepth();
  const strengthFloor = exportStrengthFloor();
  const depthRows = (state.lastResult.related || []).filter(
    (row) => depth === null || String(row.depth) === String(depth)
  );
  // 地址 TXT 跟随当前金额筛选与导出的强度门槛：筛掉轻微关联后就是
  // 干净的待跟进列表。层级 / 强度 / 金额三者可叠加。
  const rows = depthRows.filter(
    (row) => rowPassesStrengthFilter(row, strengthFloor) && rowPassesAmountFilter(row)
  );
  const amountSkipped = depthRows.length - rows.length;
  const amountNote = amountSkipped > 0 ? `，金额筛选隐藏 ${amountSkipped} 个轻微关联` : "";
  const { addresses, skippedExchange, skippedValidator, skippedPublic } = selectExportableAddresses(rows);
  if (addresses.length) {
    const lines = [
      `导出地址 TXT（层级：${depthLabelOf(depth)}）`,
      "",
      `· 层级：${depthLabelOf(depth)}`,
      `· 强度：${strengthLabelOf(strengthFloor)}`,
      `· 金额：${amountFilterActive() ? `${amountModeLabel()} ≥ ${number(amountMinValue())} TAO` : "不限"}`,
    ];
    if (amountSkipped > 0) lines.push(`· 金额筛选隐藏 ${amountSkipped} 个轻微关联`);
    if (state.removedAddresses.size) {
      lines.push(`· 已手动移除 ${state.removedAddresses.size} 个（导出仍按层级/金额，不受手动移除影响）`);
    }
    lines.push("", `最终导出 ${addresses.length} 个地址`);
    const excluded = skippedExchange + skippedValidator + skippedPublic;
    if (excluded) {
      lines.push(`已排除：交易所 ${skippedExchange}、验证者 ${skippedValidator}、公共地址 ${skippedPublic}（共 ${excluded} 个）`);
    }
    lines.push("", "条件不对可以先取消，改好筛选再操作。");
    if (!window.confirm(lines.join("\n"))) return;
  }
  if (!addresses.length) {
    const depthNote = depth === null ? "" : `（${depth} 级关联里）`;
    toast(`没有可导出的地址${depthNote}；已排除已确认交易所 ${skippedExchange} 个、验证者 ${skippedValidator} 个、公共地址 ${skippedPublic} 个${amountNote}。可把导出层级改回「全部层级」或调低金额阈值。`, true);
    return;
  }
  const blob = new Blob([addresses.join("\n") + "\n"], { type: "text/plain;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `bittensor-addresses-${String(state.lastResult.seed || "").slice(0, 8)}${depthTag(depth)}-${Date.now()}.txt`;
  link.click();
  URL.revokeObjectURL(link.href);
  const depthText = depth === null ? "全部层级" : `${depth} 级关联`;
  toast(`已导出 ${depthText} ${addresses.length} 个地址（每行一个）；已排除已确认交易所 ${skippedExchange} 个、验证者 ${skippedValidator} 个、公共地址 ${skippedPublic} 个${amountNote}。`);
});
$("#seed").addEventListener("keydown", (event) => { if (event.key === "Enter") runRelations(); });

/* 起始地址框：聚焦时自动全选原有地址，粘贴新地址直接覆盖。
   每次查新地址都要先删掉旧的，很烦；选中之后 Ctrl+V 就直接替换。

   为什么要等 mouseup：鼠标点击输入框的默认行为是"把光标放到点击位置并
   清掉选区"，在 focus 里 select() 会被这次点击立刻撤销。所以要延到
   mouseup 之后（同一帧内用 setTimeout(0)）再选一次。
   键盘 Tab 进入时不会有 mouseup 的问题，focus 里直接选就行。 */
(function enableSeedAutoSelect() {
  const input = $("#seed");
  if (!input) return;
  let pointerSelecting = false;

  input.addEventListener("focus", () => {
    // 用键盘进入（Tab / 快捷键）时没有鼠标操作，直接全选。
    if (pointerSelecting) return;
    if (input.value) input.select();
  });

  input.addEventListener("mousedown", () => {
    // 已经聚焦的情况下再点，用户可能想改中间某个字符，不强行全选。
    pointerSelecting = input === document.activeElement;
  });

  input.addEventListener("mouseup", () => {
    if (pointerSelecting) { pointerSelecting = false; return; }
    pointerSelecting = false;
    // 未聚焦 → 这次点击聚焦：等点击的默认行为跑完再全选。
    if (input.value) window.setTimeout(() => input.select(), 0);
  });

  // 失焦时收起选区，避免"看起来一直高亮"的错觉。
  input.addEventListener("blur", () => {
    const value = input.value;
    const start = input.selectionStart;
    const end = input.selectionEnd;
    if (start !== null && end !== null && start !== end) {
      // 延迟到焦点真正移走后取消选区（同步取消会被浏览器忽略）。
      window.setTimeout(() => {
        try { input.setSelectionRange(value.length, value.length); } catch (e) { /* 忽略 */ }
      }, 0);
    }
    // 光标挪到末尾还不够：输入框宽度不够时，浏览器只按光标位置滚一次，
    // 失焦后又会回到开头。显式滚到最右，保证窄框里优先露出「后四位」。
    revealSeedTail(input);
  });

  // 宽度不够（地址放不下）时优先显示尾部：SS58 前 4 位几乎都一样（都是 5 开头），
  // 真正能区分地址的是后 4 位——界面上到处用 `5D3i…b8D1` 这种掩码，用户记住的
  // 也是尾巴。原生 input 默认只显示开头，等于把最有用的部分裁掉了。
  function revealSeedTail(el) {
    if (!el) return;
    if (el.scrollWidth <= el.clientWidth + 1) return; // 放得下就不动
    el.scrollLeft = el.scrollWidth;
  }
  window.revealSeedTail = revealSeedTail;
  revealSeedTail(input);

  // 窗口变窄导致地址被裁时，重新把视图拉到尾部（宽度变化会让浏览器重置滚动）。
  window.addEventListener("resize", () => revealSeedTail(input));
})();
$("#license-activate").addEventListener("click", activateLicense);
const accessLoginButton = $("#access-login");
if (accessLoginButton) accessLoginButton.addEventListener("click", submitAccessToken);
const launchRemoteButton = $("#launch-remote");
if (launchRemoteButton) {
  launchRemoteButton.addEventListener("click", () => launchAccessMode("remote"));
}
const launchTunnelButton = $("#launch-tunnel");
if (launchTunnelButton) {
  launchTunnelButton.addEventListener("click", () => launchAccessMode("tunnel"));
}
const accessTokenInput = $("#access-token");
if (accessTokenInput) {
  accessTokenInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter") submitAccessToken();
  });
}
$("#copy-machine").addEventListener("click", async () => {
  const code = $("#license-machine").textContent.trim();
  if (!code || code === "读取中…") return;
  try {
    await navigator.clipboard.writeText(code);
    toast("机器码已复制，发给管理员即可换取授权码。");
  } catch (_) {
    toast(`机器码：${code}`, true);
  }
});

(async function bootstrap() {
  loadAmountFilter();
  loadBalanceFilter();
  syncAmountFilterControls();
  // 取回上次查询用的起始地址（纯前端记忆，与登录/授权无关）。
  restoreSeed();
  // 远程面板的折叠状态也要在首次渲染前恢复，否则会闪一下再收起。
  restoreRemoteFold();
  // 名字回填：刷新后输入框要显示上次保存的名字。
  renderClientName();
  // 甲方案：主机跑服务，其余设备只当浏览器客户端。先过访问口令再谈业务。
  const access = await loadAccessStatus();
  applyAccessStatus(access);
  if (access && access.required) return; // 未过口令时只留口令框
  const status = await loadLicenseStatus();
  applyLicenseStatus(status);
  if (!status.licensed) return; // 未激活时只留激活页，不请求业务接口
  const initialView = String(location.hash || "").replace("#", "");
  if (["history", "library", "events", "shorts", "method", "release"].includes(initialView)) {
    navigate(initialView, false);
  }
  loadOverview();
  loadVersionInfo();
  loadCategories();
  loadRemovedRelations();
  checkExchangeSyncNotice();
  refreshSubnetOwnerSyncStatus();
})();
