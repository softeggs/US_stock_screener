#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python="$root/backend/.venv/bin/python"
prepare_only=0
case "${1:-}" in
  '') ;;
  --prepare) prepare_only=1 ;;
  -h|--help) printf '用法 %s [--prepare]\n' "${0##*/}"; exit 0 ;;
  *) printf '未知参数 %s\n' "$1" >&2; exit 2 ;;
esac

command -v npm >/dev/null || { printf '请先安装 Node.js 20 或 22。\n' >&2; exit 1; }
if [[ ! -x "$python" ]]; then
  launcher="$(command -v python3.12 || command -v python3 || true)"
  if [[ -z "$launcher" ]] || ! "$launcher" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
    printf '请先安装 Python 3.12。\n' >&2
    exit 1
  fi
  "$launcher" -m venv "$root/backend/.venv"
fi

# 分支切换后按依赖文件的内容重新准备环境，日常启动不重复联网。
requirements="$root/backend/requirements.txt"
python_stamp="$root/backend/.venv/.screener-requirements"
python_digest="$(shasum -a 256 "$requirements" | cut -d ' ' -f 1)"
if [[ ! -f "$python_stamp" || "$(cat "$python_stamp")" != "$python_digest" ]]; then
  "$python" -m pip install -r "$requirements"
  printf '%s\n' "$python_digest" > "$python_stamp"
fi

for target in frontend desktop; do
  directory="$root/$target"
  lock_digest="$(shasum -a 256 "$directory/package-lock.json" | cut -d ' ' -f 1)"
  lock_stamp="$directory/node_modules/.screener-lock"
  if [[ ! -f "$lock_stamp" || "$(cat "$lock_stamp")" != "$lock_digest" ]]; then
    npm --prefix "$directory" ci
    printf '%s\n' "$lock_digest" > "$lock_stamp"
  fi
done

if ((prepare_only)); then exit 0; fi
exec npm --prefix "$root/desktop" start
