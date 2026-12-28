#!/usr/bin/env bash
# Player B (Nemotron 3) 用の llama-server を起動する。
#
#   ./scripts/start_vlm.sh            # フォアグラウンド
#   ./scripts/start_vlm.sh --daemon   # バックグラウンド (ログ: /tmp/aireversi-vlm.log)
#
# LLaVA-NPU の起動設定をそのまま使う（確定事項5）:
#   * HSA_OVERRIDE_GFX_VERSION は設定しない（gfx1151 ネイティブビルドのため）。
#   * --reasoning off が必須。これが無いとテンプレートが必ず <think> を開き、
#     その中のトークンが1つも文字にならないまま max_tokens に達する。
#   * --reasoning-format は既定の auto のまま。--reasoning off と併せると
#     空の <think></think> が取り除かれ、content が厳密なJSONだけになる。
#
# 既知の問題（README「VLM に関する既知の問題」参照）:
#   長いプロンプト（特に英語）を1回でも投げると llama-server が
#   「以後ずっと空応答」の状態に固定される。プロセス再起動でしか復旧しない。
#   そのため server/vlm.py のプロンプトは短い日本語で固定してある。
#
# なお response_format の JSON スキーマ指定（文法制約）はこのビルドでは
# "Failed to initialize samplers" になるため使えない。スキーマ無しの
# {"type": "json_object"} は動作するので、そちらを server/vlm.py で使っている。
set -euo pipefail

LLAMA_BIN="${LLAMA_BIN:-$HOME/llama.cpp/build/bin/llama-server}"
VLM_MODEL="${VLM_MODEL:-$HOME/nemotron-3/NVIDIA-Nemotron-3-Nano-Omni-30B-A3B-Reasoning-UD-Q4_K_XL.gguf}"
VLM_MMPROJ="${VLM_MMPROJ:-$HOME/nemotron-3/mmproj-F16.gguf}"
PORT="${VLM_PORT:-9931}"
CTX="${VLM_CTX:-8192}"
LOG="${VLM_LOG:-/tmp/aireversi-vlm.log}"

for f in "$LLAMA_BIN" "$VLM_MODEL" "$VLM_MMPROJ"; do
    [[ -e "$f" ]] || { echo "ERROR: not found: $f" >&2; exit 1; }
done

unset HSA_OVERRIDE_GFX_VERSION
# ROCm 10.2 の分割インストールを優先。別の配置は ROCM_PATH で指定できる。
if [[ -z "${ROCM_PATH:-}" ]]; then
    if [[ -d /opt/rocm/core-10.2 ]]; then
        ROCM_PATH=/opt/rocm/core-10.2
    elif [[ -d /opt/rocm/core-10.0 ]]; then
        ROCM_PATH=/opt/rocm/core-10.0
    else
        ROCM_PATH=/opt/rocm
    fi
fi
export ROCM_PATH
export HIP_VISIBLE_DEVICES="${HIP_VISIBLE_DEVICES:-0}"
export LD_LIBRARY_PATH="$ROCM_PATH/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

# --parallel 1 は必須。既定の n_slots=4 / kv_unified=true だと、マルチモーダル
# 要求の出力が静かに壊れ、モデルが JSON ではない文字列を返すようになる
# （初回パース成功率が 100% → 12〜25% まで落ちる）。単一スロットにすると
# kv_unified=false になり、記事に記録した 100% が再現する。
# これは 5.1 の「空応答固定」とは別の現象で、あちらは --parallel 1 では
# 復旧しない（TECHNICALJ.md 5.1）。混同しないこと。
cmd=("$LLAMA_BIN" -m "$VLM_MODEL" --mmproj "$VLM_MMPROJ"
     -c "$CTX" -ngl 99 --port "$PORT" --host 127.0.0.1
     --reasoning off --parallel 1)

stop_existing() {
    # 既に動いている llama-server を止める。空応答固定からの復旧はプロセス再起動
    # でしか直らないので、ここで確実に落としておかないと「復旧したつもりで
    # 壊れたままのサーバが応答し続ける」ことになる。
    local pids
    pids=$(pgrep -x llama-server || true)
    if [[ -n "$pids" ]]; then
        echo "stopping running llama-server (pid: $(echo "$pids" | tr '\n' ' '))"
        kill $pids 2>/dev/null || true
        for _ in $(seq 1 20); do
            pgrep -x llama-server >/dev/null || break
            sleep 0.5
        done
        pgrep -x llama-server >/dev/null && kill -9 $(pgrep -x llama-server) 2>/dev/null || true
        sleep 1
    fi
}

stop_existing

if [[ "${1:-}" == "--daemon" ]]; then
    echo "starting llama-server on :$PORT (log: $LOG)"
    nohup "${cmd[@]}" >"$LOG" 2>&1 &
    echo "pid $!"
    for _ in $(seq 1 120); do
        if curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
            echo "ready: http://127.0.0.1:$PORT"
            exit 0
        fi
        sleep 2
    done
    echo "WARNING: server did not become healthy in 240s; check $LOG" >&2
    exit 1
fi

exec "${cmd[@]}"
