#!/usr/bin/env bash
# start_all.sh で起動した AIreversi 一式を止める。
#
#   ./stop_all.sh
#
# tmux ウィンドウに Ctrl-C を送って行儀よく落とし（ゲームサーバは撮影用の
# Chromium を閉じ、llama-server はモデルを解放する）、残ったものを片付ける。
#
# tmux を使わずに起動した場合や、対局中の自動復旧で llama-server が
# tmux の外に出た場合（README の既知の問題を参照）も拾えるよう、
# 最後にポートとプロセス名でも確認する。
set -uo pipefail   # -e は付けない: tmux が無くても後片付けを続ける

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SESSION="${SESSION:-aireversi}"
PORT="${PORT:-8000}"
VLM_PORT="${VLM_PORT:-8081}"
GRACEFUL_WAIT="${GRACEFUL_WAIT:-5}"

stopped_something=0

# --- 1. tmux セッション ------------------------------------------------------

if command -v tmux >/dev/null && tmux has-session -t "$SESSION" 2>/dev/null; then
    echo "tmux セッション '$SESSION' に Ctrl-C を送ります..."
    for win in serve vlm; do
        if tmux list-windows -t "$SESSION" -F "#{window_name}" 2>/dev/null \
                | grep -qx "$win"; then
            tmux send-keys -t "$SESSION:$win" C-c
        fi
    done
    echo "終了処理を ${GRACEFUL_WAIT} 秒待ちます..."
    sleep "$GRACEFUL_WAIT"
    tmux kill-session -t "$SESSION" 2>/dev/null && echo "tmux セッションを終了しました"
    stopped_something=1
fi

# --- 2. ゲームサーバ（ポートで特定する） -------------------------------------

if command -v fuser >/dev/null && fuser -s "$PORT/tcp" 2>/dev/null; then
    echo "ポート $PORT のゲームサーバを停止します..."
    fuser -k -TERM "$PORT/tcp" >/dev/null 2>&1
    sleep 2
    fuser -s "$PORT/tcp" 2>/dev/null && fuser -k -KILL "$PORT/tcp" >/dev/null 2>&1
    stopped_something=1
fi

# --- 3. llama-server（プロセス名で特定する） ---------------------------------
# プロセス名の完全一致で探す。-f で探すとこのスクリプト自身のコマンドラインに
# マッチして自分を殺しかねない。

if pgrep -x llama-server >/dev/null; then
    echo "llama-server を停止します..."
    pkill -x llama-server
    for _ in $(seq 1 20); do
        pgrep -x llama-server >/dev/null || break
        sleep 0.5
    done
    pgrep -x llama-server >/dev/null && pkill -9 -x llama-server
    stopped_something=1
fi

# --- 4. 撮影用の Chromium（Playwright が起動したものだけ） -------------------
# ms-playwright 配下のパスでマッチさせるので、ユーザーが普段使っている Chrome は
# 巻き込まない。通常はゲームサーバの終了時に閉じるが、強制終了で残ることがある。

PW_DIR="$HOME/.cache/ms-playwright"
if pgrep -f "$PW_DIR" >/dev/null; then
    echo "撮影用の Chromium が残っているので閉じます..."
    pkill -f "$PW_DIR"
    sleep 1
    pgrep -f "$PW_DIR" >/dev/null && pkill -9 -f "$PW_DIR"
    stopped_something=1
fi

# --- 結果 -------------------------------------------------------------------

if [[ "$stopped_something" == "0" ]]; then
    echo "動いているものはありませんでした。"
else
    echo "停止しました。"
fi

leftovers=""
command -v fuser >/dev/null && fuser -s "$PORT/tcp" 2>/dev/null && leftovers+=" ポート$PORT"
command -v fuser >/dev/null && fuser -s "$VLM_PORT/tcp" 2>/dev/null && leftovers+=" ポート$VLM_PORT"
pgrep -x llama-server >/dev/null && leftovers+=" llama-server"
if [[ -n "$leftovers" ]]; then
    echo "WARNING: まだ残っています:$leftovers" >&2
    exit 1
fi
