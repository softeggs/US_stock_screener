"""在本机登记 Ras 发件应用凭据和通知组。"""

from argparse import ArgumentParser
from getpass import GetPassWarning, getpass
import sys
import warnings

import httpx

from app.config import DATA_DIR
from app.ras_relay import CREDENTIAL_NAME, CREDENTIAL_USER, ORIGIN, TOKEN_PATTERN, RelayTargets, system_keyring


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--origin', default=ORIGIN, choices=(ORIGIN, 'https://notify.lasi.club'), help='Ras HTTPS 入口')
    parser.add_argument('--group', required=True, help='通知组编号')
    parser.add_argument('--device', action='append', default=[], help='仅通知指定设备，可以重复使用')
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error('请在本机交互终端运行，凭据需要隐藏输入')
    targets = RelayTargets.model_validate({'origin': args.origin, 'group_id': args.group, 'device_ids': args.device})
    targets.route()
    backend = system_keyring()
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        value = getpass('发件应用凭据：').strip()
    if not TOKEN_PATTERN.fullmatch(value):
        parser.error('发件应用凭据格式无效')
    # 预览只核对授权和接收设备，不会产生通知。
    try:
        response = httpx.post(targets.origin + '/api/apps/preview', json=targets.route(),
                              headers={'Authorization': f'Bearer {value}'}, timeout=10)
        response.raise_for_status()
        devices = response.json()['targets']
        if not isinstance(devices, list) or not devices:
            parser.error('目标组没有可接收设备')
    except httpx.HTTPStatusError as error:
        parser.error(f'通知目标验证失败（HTTP {error.response.status_code}），请检查应用凭据和组权限')
    except (httpx.RequestError, KeyError, ValueError, TypeError):
        parser.error('无法核对通知目标，请检查公网服务和网络连接')
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    file = DATA_DIR / 'ras-relay.json'
    temporary = file.with_suffix('.tmp')
    # 本机配置只存目标，实际发件凭据始终由系统凭据库提供。
    temporary.write_text(targets.model_dump_json(indent=2), encoding='utf-8')
    try:
        backend.set_password(CREDENTIAL_NAME, CREDENTIAL_USER, value)
        temporary.replace(file)
    finally:
        temporary.unlink(missing_ok=True)
    print(f'Ras 转发已配置，已核对 {len(devices)} 台接收设备。重启看盘后端后生效。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
