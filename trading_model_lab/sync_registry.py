"""跨终端（Mac <-> Windows）通过内网 Gitea Package Registry 同步模型权重与账本快照 CLI。"""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

import httpx

from .config import get_ledger_db_path, get_weights_dir
from .registry import ModelRegistry

DEFAULT_GITEA_BASE = 'http://10.144.227.38:3330'
DEFAULT_OWNER = 'rjh806661562'
DEFAULT_PACKAGE = 'us-stock-quant-models'


def resolve_gitea_token() -> str:
    """优先从环境变量读取 GITEA_TOKEN，其次从本机 git credential fill 安全获取。"""
    env_tok = os.environ.get('GITEA_TOKEN', '').strip()
    if env_tok:
        return env_tok
    try:
        proc = subprocess.run(
            ['git', 'credential', 'fill'],
            input='protocol=http\nhost=10.144.227.38:3330\n\n',
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        for line in proc.stdout.splitlines():
            if line.startswith('password='):
                return line.split('=', 1)[1].strip()
    except (OSError, subprocess.SubprocessError):
        pass
    raise RuntimeError('未能读取 Gitea 访问令牌，请设置环境变量 GITEA_TOKEN 或写入本机 git credential')


def push_model_weight(version: str, *, gitea_base: str = DEFAULT_GITEA_BASE) -> str:
    """上传指定版本的 model.txt 与 manifest.json 至 Gitea Generic Package。"""
    reg = ModelRegistry()
    manifest = reg.get_manifest(version)
    if manifest is None:
        raise KeyError(f'未找到模型版本元数据: {version}')
    weight_name = manifest.weight_filename or 'model.txt'
    weight_path = get_weights_dir() / version / weight_name
    if not weight_path.is_file():
        raise FileNotFoundError(f'未找到模型权重文件: {weight_path}')

    token = resolve_gitea_token()
    url = f'{gitea_base.rstrip("/")}/api/packages/{DEFAULT_OWNER}/generic/{DEFAULT_PACKAGE}/{version}/{weight_name}'
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        resp = client.put(
            url,
            content=weight_path.read_bytes(),
            headers={'Authorization': f'token {token}'},
        )
        resp.raise_for_status()
    return url


def pull_model_weight(version: str, *, gitea_base: str = DEFAULT_GITEA_BASE) -> Path:
    """从 Gitea Generic Package 拉取指定模型权重到本地共享运行态目录。"""
    reg = ModelRegistry()
    manifest = reg.get_manifest(version)
    weight_name = (manifest.weight_filename if manifest else None) or 'model.txt'
    token = resolve_gitea_token()
    url = f'{gitea_base.rstrip("/")}/api/packages/{DEFAULT_OWNER}/generic/{DEFAULT_PACKAGE}/{version}/{weight_name}'
    target_dir = get_weights_dir() / version
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / weight_name
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        resp = client.get(url, headers={'Authorization': f'token {token}'})
        resp.raise_for_status()
        target_path.write_bytes(resp.content)
    return target_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='跨终端 Gitea 模型权重同步工具')
    sub = parser.add_subparsers(dest='cmd', required=True)

    p_push = sub.add_parser('push-model', help='推送模型权重至内网 Gitea Generic Package')
    p_push.add_argument('version', help='模型版本号，如 v0.1.0-lgbm-tech-v1')

    p_pull = sub.add_parser('pull-model', help='从内网 Gitea Generic Package 拉取模型权重')
    p_pull.add_argument('version', help='模型版本号')

    sub.add_parser('status', help='查看本地共享运行态路径与已归档版本')

    args = parser.parse_args(argv)
    if args.cmd == 'push-model':
        url = push_model_weight(args.version)
        print(f'已成功推送模型权重至: {url}')
    elif args.cmd == 'pull-model':
        path = pull_model_weight(args.version)
        print(f'已成功拉取模型权重至: {path}')
    elif args.cmd == 'status':
        reg = ModelRegistry()
        print('Weights Dir:', get_weights_dir())
        print('Ledger DB:', get_ledger_db_path())
        for m in reg.list_manifests():
            print(f' - {m.version} [{m.model_type}] {m.name}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
