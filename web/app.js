"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const MARGIN = 28;       // 座標ラベル用の余白
const CELL = 64;
const BOARD = CELL * 8;  // 512
const COLS = "ABCDEFGH";

const layers = {
  bg: document.getElementById("layer-bg"),
  labels: document.getElementById("layer-labels"),
  grid: document.getElementById("layer-grid"),
  hints: document.getElementById("layer-hints"),
  stones: document.getElementById("layer-stones"),
  cellLabels: document.getElementById("layer-cell-labels"),
  marker: document.getElementById("layer-marker"),
  hit: document.getElementById("layer-hit"),
};

const el = {
  status: document.getElementById("status"),
  notice: document.getElementById("notice"),
  blackCount: document.getElementById("black-count"),
  whiteCount: document.getElementById("white-count"),
  blackName: document.getElementById("black-name"),
  whiteName: document.getElementById("white-name"),
  log: document.getElementById("log"),
  mode: document.getElementById("mode"),
  level: document.getElementById("level"),
  levelName: document.getElementById("level-name"),
  lockNote: document.getElementById("lock-note"),
  newGame: document.getElementById("new-game"),
  hints: document.getElementById("hints"),
  wait: document.getElementById("wait"),
  disclose: document.getElementById("disclose"),
  searchInfo: document.getElementById("search-info"),
  vlmInfo: document.getElementById("vlm-info"),
};

let state = null;
let socket = null;
let levels = [];          // /api/levels の内容（スライダーの目盛り）
let cellLabelsOn = false;  // ?cells=1（VLM撮影モード）

function svg(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (parent) parent.appendChild(node);
  return node;
}

function cellXY(col, row) {
  return [MARGIN + col * CELL, MARGIN + row * CELL];
}

/** 盤面の静的な部分（背景・罫線・座標ラベル・クリック領域）を一度だけ描く。 */
function drawStaticBoard() {
  svg("rect", { x: 0, y: 0, width: MARGIN * 2 + BOARD, height: MARGIN * 2 + BOARD,
                fill: "#12332a" }, layers.bg);
  svg("rect", { x: MARGIN, y: MARGIN, width: BOARD, height: BOARD,
                fill: "#1f7a4d" }, layers.bg);

  for (let i = 0; i <= 8; i++) {
    const p = MARGIN + i * CELL;
    svg("line", { x1: MARGIN, y1: p, x2: MARGIN + BOARD, y2: p,
                  stroke: "#0d3d28", "stroke-width": 2 }, layers.grid);
    svg("line", { x1: p, y1: MARGIN, x2: p, y2: MARGIN + BOARD,
                  stroke: "#0d3d28", "stroke-width": 2 }, layers.grid);
  }
  for (const [c, r] of [[2, 2], [2, 6], [6, 2], [6, 6]]) {
    const [x, y] = cellXY(c, r);
    svg("circle", { cx: x, cy: y, r: 4, fill: "#0d3d28" }, layers.grid);
  }

  const labelAttrs = {
    fill: "#dbe8e3", "font-size": 17, "font-family": "system-ui, sans-serif",
    "font-weight": 600, "text-anchor": "middle", "dominant-baseline": "middle",
  };
  for (let c = 0; c < 8; c++) {
    const x = MARGIN + c * CELL + CELL / 2;
    svg("text", { ...labelAttrs, x, y: MARGIN / 2 }, layers.labels).textContent = COLS[c];
    svg("text", { ...labelAttrs, x, y: MARGIN + BOARD + MARGIN / 2 }, layers.labels)
      .textContent = COLS[c];
  }
  for (let r = 0; r < 8; r++) {
    const y = MARGIN + r * CELL + CELL / 2;
    svg("text", { ...labelAttrs, x: MARGIN / 2, y }, layers.labels).textContent = r + 1;
    svg("text", { ...labelAttrs, x: MARGIN + BOARD + MARGIN / 2, y }, layers.labels)
      .textContent = r + 1;
  }

  for (let r = 0; r < 8; r++) {
    for (let c = 0; c < 8; c++) {
      const [x, y] = cellXY(c, r);
      const rect = svg("rect", { x, y, width: CELL, height: CELL,
                                 class: "cell-hit" }, layers.hit);
      rect.dataset.square = COLS[c] + (r + 1);
      rect.addEventListener("click", () => onCellClick(rect.dataset.square));
    }
  }
}

function clear(layer) {
  while (layer.firstChild) layer.removeChild(layer.firstChild);
}

/**
 * 各マスの左上に座標（A1〜H8）を描く「VLM撮影モード」（?cells=1）。
 *
 * VLM は行と列を数えるのが苦手で、盤の外周ラベルだけだと石の位置を取り違える
 * （Phase 3 の計測: マス単位の正答率 36%）。マス内に座標があれば「数える」必要が
 * 無くなる。全マスに一様に描くので、どこが空きかという情報は漏れない
 * （＝合法手一覧を渡さないという仕様 4.3 の前提は保たれる）。
 */
function drawCellLabels() {
  clear(layers.cellLabels);
  cellLabelsOn = true;
  for (let r = 0; r < 8; r++) {
    for (let c = 0; c < 8; c++) {
      const [x, y] = cellXY(c, r);
      const label = svg("text", {
        x: x + 5, y: y + 4,
        fill: "#9fb3ab", "font-size": 13, "font-weight": 600,
        "font-family": "system-ui, sans-serif",
        "text-anchor": "start", "dominant-baseline": "hanging",
      }, layers.cellLabels);
      label.textContent = COLS[c] + (r + 1);
    }
  }
}

function drawStones(boardStr) {
  clear(layers.stones);
  for (let i = 0; i < 64; i++) {
    const ch = boardStr[i];
    if (ch === ".") continue;
    const [x, y] = cellXY(i % 8, Math.floor(i / 8));
    const cx = x + CELL / 2, cy = y + CELL / 2;
    // 黒/白のコントラストを最大にしつつ、縁取りで盤面との境界を明確にする（仕様 4.3）。
    // マス内座標を描くモードでは、ラベルに石が被らないよう少し小さくする。
    svg("circle", {
      cx, cy, r: cellLabelsOn ? 24 : 26,
      fill: ch === "B" ? "#080808" : "#fdfdfd",
      stroke: ch === "B" ? "#5c6b66" : "#2b3b35",
      "stroke-width": 2,
    }, layers.stones);
  }
}

function drawHints(moves, turn) {
  clear(layers.hints);
  if (!el.hints.checked || !turn) return;
  for (const sq of moves) {
    const c = COLS.indexOf(sq[0]);
    const r = Number(sq[1]) - 1;
    const [x, y] = cellXY(c, r);
    const cx = x + CELL / 2, cy = y + CELL / 2;
    if (cellLabelsOn) {
      // VLM 撮影モードでは、印であるとはっきり分かる明るいリングにする
      svg("circle", {
        cx, cy, r: 20, fill: "none",
        stroke: "#ffd166", "stroke-width": 5,
      }, layers.hints);
    } else {
      svg("circle", {
        cx, cy, r: 9,
        fill: turn === "black" ? "#0a0a0a" : "#fdfdfd",
        "fill-opacity": 0.35,
      }, layers.hints);
    }
  }
}

function drawLastMove(last) {
  clear(layers.marker);
  if (!last) return;
  const c = COLS.indexOf(last.square[0]);
  const r = Number(last.square[1]) - 1;
  const [x, y] = cellXY(c, r);
  svg("rect", {
    x: x + 3, y: y + 3, width: CELL - 6, height: CELL - 6,
    fill: "none", stroke: "#f97316", "stroke-width": 3, rx: 4,
  }, layers.marker);
}

const KIND_LABEL = { human: "人間", ai: "Player A", vlm: "Player B・VLM" };

function statusText(s) {
  if (s.status === "finished") {
    const c = s.counts;
    if (s.winner === "draw") return `終局 — 引き分け（${c.black} - ${c.white}）`;
    const name = s.winner === "black" ? "黒" : "白";
    return `終局 — ${name}の勝ち（${c.black} - ${c.white}）`;
  }
  const name = s.turn === "black" ? "黒" : "白";
  const kind = playerLabel(s, s.turn);
  return s.thinking ? `${name}（${kind}）思考中…` : `${name}（${kind}）の手番`;
}

function renderLog(s) {
  // 履歴は差分では届かないので、末尾の1手だけ追記する。
  while (el.log.children.length > s.move_number) el.log.removeChild(el.log.lastChild);
  if (!s.last_move || el.log.children.length >= s.move_number) return;
  const li = document.createElement("li");
  li.className = s.last_move.color === "black" ? "black-move" : "white-move";
  li.textContent = `${s.last_move.color === "black" ? "●" : "○"} ${s.last_move.square}`;
  if (s.passed) {
    const span = document.createElement("span");
    span.className = "pass";
    span.textContent = `(${s.passed === "black" ? "黒" : "白"}パス)`;
    li.appendChild(span);
  }
  el.log.appendChild(li);
  el.log.scrollTop = el.log.scrollHeight;
}

function playerLabel(s, color) {
  const kind = s.players[color];
  return kind === "ai" ? `Player A・${s.level_name}` : KIND_LABEL[kind] ?? kind;
}

/**
 * Player B が何を答えたかを観戦者に見せる（仕様 4.3: VLMの発言を出すと観戦として面白い）。
 * 却下された回答とフォールバック発動も含めて全部出す。
 */
function renderVlmInfo(s) {
  const info = s.last_move && s.last_move.vlm;
  if (!info) {
    const hasVlm = Object.values(s.players).includes("vlm");
    el.vlmInfo.textContent = hasVlm ? "まだ着手していません" : "この対局では使いません";
    return;
  }
  el.vlmInfo.replaceChildren();
  const head = document.createElement("div");
  const mode = info.disclosed ? "［合法手を開示］" : "";
  head.textContent = info.fallback
    ? `${mode}ランダム合法手にフォールバック → ${s.last_move.square}`
    : `${mode}${s.last_move.square} を選択（${info.tries}回目で成立）`;
  head.className = info.fallback ? "vlm-fallback" : "vlm-ok";
  el.vlmInfo.appendChild(head);

  for (const a of info.attempts) {
    const line = document.createElement("div");
    line.className = "vlm-attempt";
    const raw = a.raw.length > 60 ? `${a.raw.slice(0, 60)}…` : a.raw;
    line.textContent = a.rejected
      ? `${a.index}. ${raw || "(空応答)"} → ${a.rejected}`
      : `${a.index}. ${raw}`;
    el.vlmInfo.appendChild(line);
  }
  if (info.error) {
    const err = document.createElement("div");
    err.className = "vlm-fallback";
    err.textContent = info.error;
    el.vlmInfo.appendChild(err);
  }
  const time = document.createElement("div");
  time.textContent = `${info.seconds.toFixed(1)} 秒`;
  el.vlmInfo.appendChild(time);
}

/** 直近の Player A の思考内容（読み深さ・完全読みか・ノード数）を表示する。 */
function renderSearchInfo(s) {
  const info = s.last_move && s.last_move.search;
  if (!info) {
    el.searchInfo.textContent = s.move_number ? "—" : "対局開始待ち";
    return;
  }
  el.searchInfo.replaceChildren();
  const depth = document.createElement("div");
  depth.textContent = info.depth
    ? `読み深さ ${info.depth} 手`
    : "ランダム着手（揺らぎ）";
  el.searchInfo.appendChild(depth);
  if (info.exact) {
    const ex = document.createElement("div");
    ex.className = "exact";
    ex.textContent = "終局まで完全読み";
    el.searchInfo.appendChild(ex);
  }
  const stats = document.createElement("div");
  stats.textContent = `${info.nodes.toLocaleString()} 局面 / ${info.seconds.toFixed(2)} 秒`;
  el.searchInfo.appendChild(stats);
}

/** 確定事項1: 強さと対局モードは対局開始前のみ変更可。 */
function setControlsLocked(locked) {
  el.level.disabled = locked;
  el.mode.disabled = locked;
  el.level.closest(".field").classList.toggle("locked", locked);
  el.mode.closest(".field").classList.toggle("locked", locked);
  el.lockNote.hidden = !locked;
}

function render(s) {
  state = s;
  drawStones(s.board);
  // Playwright 側が「撮ろうとしている局面が描画済みか」を判定するための印。
  document.body.dataset.moveNumber = String(s.move_number);
  document.body.dataset.board = s.board;
  document.body.dataset.turn = s.turn ?? "";
  drawHints(s.legal_moves, s.turn);
  drawLastMove(s.last_move);

  el.blackCount.textContent = s.counts.black;
  el.whiteCount.textContent = s.counts.white;
  el.blackName.textContent = playerLabel(s, "black");
  el.whiteName.textContent = playerLabel(s, "white");
  setControlsLocked(s.status === "playing" && s.move_number > 0);
  renderSearchInfo(s);
  renderVlmInfo(s);
  if (typeof s.wait_enabled === "boolean") el.wait.checked = s.wait_enabled;
  if (typeof s.disclose_legal_moves === "boolean") {
    el.disclose.checked = s.disclose_legal_moves;
  }
  for (const row of document.querySelectorAll(".score-row")) {
    row.classList.toggle("active", row.dataset.color === s.turn);
  }
  el.status.textContent = statusText(s);

  const clickable = s.status === "playing" && s.players[s.turn] === "human";
  const legal = new Set(s.legal_moves);
  for (const rect of layers.hit.children) {
    rect.classList.toggle("playable", clickable && legal.has(rect.dataset.square));
  }
  renderLog(s);
}

function notify(message, isError = false) {
  el.notice.textContent = message;
  el.notice.classList.toggle("error", isError);
}

function onCellClick(square) {
  if (!state || state.status !== "playing") return;
  if (state.players[state.turn] !== "human") {
    notify("Player A の手番です", true);
    return;
  }
  if (!state.legal_moves.includes(square)) {
    notify(`${square} には置けません`, true);
    return;
  }
  notify("");
  send({ type: "move", square });
}

function send(msg) {
  if (socket && socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(msg));
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  socket = new WebSocket(`${proto}://${location.host}/ws`);
  socket.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "state") {
      const fresh = state && msg.move_number < state.move_number;
      if (fresh) el.log.replaceChildren();
      render(msg);
      if (msg.passed) {
        notify(`${msg.passed === "black" ? "黒" : "白"}は打てる手がないためパス`);
      }
    } else if (msg.type === "error") {
      notify(msg.message, true);
    }
  };
  socket.onclose = () => {
    el.status.textContent = "切断されました — 再接続中…";
    setTimeout(connect, 1500);
  };
}

function currentLevel() {
  return levels[Number(el.level.value) - 1];
}

function syncLevelName() {
  const lv = currentLevel();
  if (lv) el.levelName.textContent = lv.name;
}

el.level.addEventListener("input", syncLevelName);
el.hints.addEventListener("change", () => {
  if (state) drawHints(state.legal_moves, state.turn);
});
// ウエイトは対局中でも切り替えられる（強さと違い、確定事項1の対象外）
el.wait.addEventListener("change", () => {
  send({ type: "wait", enabled: el.wait.checked });
});
el.disclose.addEventListener("change", () => {
  send({ type: "disclose", enabled: el.disclose.checked });
});
el.newGame.addEventListener("click", () => {
  const lv = currentLevel();
  el.log.replaceChildren();
  notify("");
  send({ type: "new_game", mode: el.mode.value, level: lv ? lv.key : "intermediate" });
});

async function loadLevels() {
  const res = await fetch("/api/levels");
  levels = (await res.json()).levels;
  el.level.max = String(levels.length);
  syncLevelName();
}

/**
 * URL パラメータで固定局面を表示するモード（Phase 3 の読み取り精度検証用）。
 *   /?board=<64文字 B/W/.>&turn=black&hints=0
 * WebSocket には接続せず、渡された盤面をそのまま描画するだけ。
 */
function staticBoardFromQuery() {
  const params = new URLSearchParams(location.search);
  if (params.get("hints") === "0") el.hints.checked = false;
  if (params.get("cells") === "1") drawCellLabels();
  const board = params.get("board");
  if (!board || board.length !== 64) return null;
  const count = (ch) => [...board].filter((c) => c === ch).length;
  return {
    type: "state", mode: "static", level: null, level_name: "—",
    players: { black: "human", white: "human" },
    board,
    turn: params.get("turn") === "white" ? "white" : "black",
    // 固定局面モードでは合法手をサーバから受け取れないので、必要なら URL で渡す
    legal_moves: (params.get("moves") || "").split(",").filter(Boolean),
    counts: { black: count("B"), white: count("W") },
    empties: count("."), move_number: 0, last_move: null, passed: null,
    status: "playing", winner: null, thinking: null,
  };
}

drawStaticBoard();
const fixed = staticBoardFromQuery();
if (fixed) {
  render(fixed);
  el.status.textContent = "固定局面表示（検証用）";
} else {
  loadLevels();
  connect();
}
