#!/usr/bin/env bash
# AIreversi をまとめて起動する。
#
#   ./start_all.sh              # llama-server(Player B) + ゲームサーバ + Chrome
#   ./start_all.sh --no-vlm     # Player B を使わない（llama-server を起動しない）
#   ./start_all.sh --no-browser # Chrome を開かない
#   ./start_all.sh --port 8100  # ゲームサーバのポートを変える
#
# tmux セッション "aireversi" に2つのウィンドウを作る:
#   vlm   … llama-server (Nemotron 3)。Player B の推論
#   serve … uvicorn (ゲームサーバ)。Player B の撮影用 Chromium もこの中から起動される
#
# 停止は ./stop_all.sh。
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SESSION="${SESSION:-aireversi}"
PORT="${PORT:-8000}"
VLM_PORT="${VLM_PORT:-9931}"
HOST="${HOST:-127.0.0.1}"
WITH_VLM=1
OPEN_BROWSER=1
SERVER_TIMEOUT=30    # ゲームサーバの待ち時間（秒）
VLM_TIMEOUT=300      # llama-server は 24GB のモデルを読むので長め（秒）

while [[ $# -gt 0 ]]; do
    case "$1" in
        --no-vlm)     WITH_VLM=0; shift ;;
        --no-browser) OPEN_BROWSER=0; shift ;;
        --port)       PORT="$2"; shift 2 ;;
        -h|--help)    sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'; exit 0 ;;
        *) echo "ERROR: 不明な引数: $1（--help を参照）" >&2; exit 2 ;;
    esac
done

URL="http://${HOST}:${PORT}/"
PYTHON="$PROJECT_DIR/.venv/bin/python"

# --- 前提チェック -----------------------------------------------------------

command -v tmux >/dev/null || {
    echo "ERROR: tmux がありません。sudo apt install tmux" >&2; exit 1; }

[[ -x "$PYTHON" ]] || {
    echo "ERROR: venv がありません: $PYTHON" >&2
    echo "       cd $PROJECT_DIR && uv venv --python 3.12 && uv pip install -e '.[dev]'" >&2
    exit 1; }

"$PYTHON" -c "import fastapi, uvicorn, playwright" 2>/dev/null || {
    echo "ERROR: 依存パッケージが入っていません。" >&2
    echo "       cd $PROJECT_DIR && uv pip install -e '.[dev]'" >&2
    exit 1; }

# Playwright のブラウザ本体は venv とは別に落とす必要がある
if ! compgen -G "$HOME/.cache/ms-playwright/chromium-*" >/dev/null; then
    echo "ERROR: Playwright の Chromium がありません（Player B の撮影に必要）。" >&2
    echo "       $PYTHON -m playwright install chromium" >&2
    exit 1
fi

if tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "ERROR: tmux セッション '$SESSION' が既に動いています。" >&2
    echo "       先に ./stop_all.sh を実行してください。" >&2
    exit 1
fi

if ss -ltn "sport = :$PORT" 2>/dev/null | grep -q LISTEN; then
    echo "ERROR: ポート $PORT が既に使われています（./stop_all.sh で止まるかもしれません）。" >&2
    exit 1
fi

# --- 起動 -------------------------------------------------------------------

echo "tmux セッション '$SESSION' を作成します"
tmux new-session -d -s "$SESSION" -n vlm -c "$PROJECT_DIR"

if [[ "$WITH_VLM" == "1" ]]; then
    # start_vlm.sh は起動前に既存の llama-server を止める（空応答固定からの
    # 復旧はプロセス再起動でしか直らないため。README の既知の問題を参照）
    tmux send-keys -t "$SESSION:vlm" "./scripts/start_vlm.sh" C-m
else
    tmux send-keys -t "$SESSION:vlm" \
        "echo '--no-vlm で起動したため llama-server は起動していません。'" C-m
fi

tmux new-window -t "$SESSION:" -n serve -c "$PROJECT_DIR"
tmux send-keys -t "$SESSION:serve" \
    "$PYTHON -m uvicorn server.app:app --host $HOST --port $PORT" C-m

# --- 起動待ち ---------------------------------------------------------------

printf "ゲームサーバの起動を待っています"
for _ in $(seq 1 "$SERVER_TIMEOUT"); do
    if curl -sf -o /dev/null "$URL"; then echo " → OK ($URL)"; break; fi
    printf "."; sleep 1
done
curl -sf -o /dev/null "$URL" || {
    echo
    echo "WARNING: ${SERVER_TIMEOUT}秒でゲームサーバが応答しませんでした。" >&2
    echo "         tmux attach -t $SESSION → Ctrl-b 1 でログを確認してください。" >&2
}

if [[ "$WITH_VLM" == "1" ]]; then
    printf "llama-server (Nemotron 3) の起動を待っています"
    for _ in $(seq 1 "$VLM_TIMEOUT"); do
        if curl -sf -o /dev/null "http://127.0.0.1:${VLM_PORT}/health"; then
            echo " → OK (:$VLM_PORT)"; break
        fi
        printf "."; sleep 1
    done
    curl -sf -o /dev/null "http://127.0.0.1:${VLM_PORT}/health" || {
        echo
        echo "WARNING: llama-server がまだ応答しません（モデル読み込みに時間がかかります）。" >&2
        echo "         tmux attach -t $SESSION → Ctrl-b 0 でログを確認してください。" >&2
    }
fi

if [[ "$OPEN_BROWSER" == "1" ]] && command -v google-chrome >/dev/null; then
    google-chrome "$URL" >/dev/null 2>&1 &
fi

cat <<EOF

AIreversi を起動しました。

  画面    : $URL
  ログ    : tmux attach -t $SESSION   （Ctrl-b 0 = vlm, Ctrl-b 1 = serve, Ctrl-b d で戻る）
  停止    : ./stop_all.sh

EOF
