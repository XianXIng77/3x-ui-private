"""One local systemd socket connection per request. Only --panel uses this module."""
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

# setup-domain.sh uses isolated mode, which excludes even this script's directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import domain_tls as tls

HISTORY = tls.STATE / 'preflight.json'


def now():
    return time.time_ns() // 1_000_000


def validate(data, cfg):
    name = data['domain']
    tls.require(tls.domain_name(name) == name and name.count('.') >= 2, '请输入独立的节点子域名')
    tls.require(not cfg or cfg['domain'] == name, '此服务器已绑定其他节点域名，不能覆盖已有续期配置')
    ip = ipaddress.IPv4Address(data['ip'])
    tls.require(ip.is_global and not ip.is_multicast, '请指定公网 IPv4')
    tls.require(type(data['port']) is int and 1 <= data['port'] <= 65535, '端口不合法')
    tls.require(re.fullmatch(r'[a-zA-Z0-9_.-]{20,256}', data['token']), 'Token 格式错误')
    email = data['email']
    tls.require(len(email) <= 254 and (not email or re.fullmatch(r'[^\s@-][^\s@]*@[^\s@]+', email))
                and email.isprintable(), '邮箱格式错误')


def read_history():
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


def save(tasks):
    tls.atomic(HISTORY, json.dumps(tasks).encode())


def recover(tasks):
    # Holding the same lock as CLI/cron proves the previous worker exited.
    if tasks and tasks[0]['state'] == 'running':
        tasks[0].update(state='failed', error='上次任务中断或超时，请核对当前 DNS 和证书状态')
        save(tasks)
    return tasks


def history():
    tasks = read_history()
    if tasks and tasks[0]['state'] == 'running':
        try:
            with tls.state_lock():
                return recover(read_history())
        except BlockingIOError:
            pass
    return tasks


def message(exc):
    # Never forward subprocess stderr, argv, provider bodies, or the input JSON.
    if isinstance(exc, tls.SetupError):
        return str(exc)
    if isinstance(exc, BlockingIOError):
        return '已有前置任务或续期任务正在执行，请稍后重试'
    if isinstance(exc, subprocess.CalledProcessError):
        return f'外部命令执行失败（退出码 {exc.returncode}），请检查对应步骤的服务和日志'
    if isinstance(exc, (TypeError, ValueError, KeyError, AttributeError)):
        return '参数或服务器配置格式错误'
    if isinstance(exc, OSError):
        return '无法访问所需的网络服务、端口或文件，请检查服务器环境'
    return '前置任务执行失败，请检查服务器环境'


def run(data, cfg, respond):
    tasks = recover(read_history())[:19]
    task = dict(id=uuid.uuid4().hex, domain=data['domain'], port=data['port'], ip=data['ip'],
                started=now(), state='running', step='environment', done={}, skipped=False)
    tasks.insert(0, task)
    save(tasks)

    def step(name, skipped=False):
        if skipped:
            task['skipped'] = True
        else:
            task['done'][task['step']] = now()
        task['step'] = name
        save(tasks)

    try:
        # Acknowledge before starting slow work. The worker owns the lock and
        # continues after the panel closes the connection or restarts.
        respond(dict(tasks=tasks))
        verified, notice = tls.execute(None, cfg, panel=data, step=step)
        task['done']['dryRun'] = now()
        # 端口/安全组/入站未就绪时只给提示，任务照样算完成（8/8 → 100%）
        if notice:
            task['error'] = notice
        task.update(state='success', step='dryRun')
    except Exception as exc:
        task.update(state='failed', error=message(exc))
    save(tasks)


def handle(data, respond):
    op = data['operation']
    if op == 'history':
        respond(dict(tasks=history()))
        return
    tls.require(op in ('preview', 'start'), '未知操作')
    with tls.state_lock():
        cfg = tls.load_config()
        validate(data, cfg)
        if op == 'preview':
            plan, _ = tls.dns_plan(data['domain'], data['ip'], data['token'])
            respond(dict(plan=plan))
            return
        tls.require(data.get('confirmed') is True and re.fullmatch(r'[a-f0-9]{64}', data['digest']),
                    '请先核对记录并同意证书服务条款')
        run(data, cfg, respond)


def main():
    os.umask(0o077)
    with socket.fromfd(0, socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        # Do not let docker/Certbot inherit the request stream on stdin.
        with open(os.devnull, 'rb') as null:
            os.dup2(null.fileno(), 0)
        conn.settimeout(10)

        def respond(reply):
            conn.sendall(json.dumps(reply).encode() + b'\n')
            conn.close()

        try:
            tls.require(os.geteuid() == 0, '请使用 root 运行宿主机服务')
            with conn.makefile('rb') as f:
                line = f.readline(8193)
            tls.require(len(line) <= 8192 and line.endswith(b'\n'), '请求格式错误')
            handle(json.loads(line), respond)
        except Exception as exc:
            if conn.fileno() >= 0:
                respond(dict(error=message(exc)))


if __name__ == '__main__':
    main()
