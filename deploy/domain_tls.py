"""Single-domain DNS and TLS management for a private 3X-UI installation."""
import argparse, fcntl, getpass, hashlib, http.client, ipaddress, json, os, re
import shutil, socket, ssl, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / 'ssl'
CONF = STATE / 'domain.json'
TOKEN = STATE / 'secrets/cloudflare.ini'
CRON = Path('/etc/cron.d/threeui-domain')
COMPOSE = ROOT / 'deploy/domain-compose.yml'


class SetupError(RuntimeError):
    """Operator-facing message without command arguments or credential values."""


def require(ok, msg):
    if not ok:
        raise SetupError(msg)


def run(*args, data=None):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True).stdout


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def domain_name(name):
    name = name.strip().lower().rstrip('.')
    labels = name.split('.')
    require(len(labels) >= 2 and len(name) <= 253 and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', x) for x in labels), '域名格式错误，请输入完整英文域名，不含协议和端口')
    return name


def request(host, path, token=None, body=None, method='GET'):
    conn = http.client.HTTPSConnection(host, timeout=15)
    try:
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        conn.request(method, path, json.dumps(body) if body else None, headers)
        res = conn.getresponse()
        raw = res.read()
        require(200 <= res.status < 300, f'{host} HTTP {res.status}，检查网络或 API Token 权限')
        if not token:
            return raw.decode().strip()
        result = json.loads(raw)
        require(result['success'], 'Cloudflare API 请求失败')
        return result['result']
    finally:
        conn.close()


def interactive_dns(name, port, old):
    require(sys.stdin.isatty(), '请在交互终端输入 Token')
    try:
        guess = request('api.ipify.org', '/')
    except (OSError, RuntimeError):
        guess = ''
    ip = input(f'服务器公网 IPv4 [{guess}]：').strip() or guess
    addr = ipaddress.IPv4Address(ip)
    require(addr.is_global and not addr.is_multicast, '请指定公网 IPv4')
    reuse = TOKEN.exists()
    token = getpass.getpass('Cloudflare API Token（不回显）' + ('，回车复用：' if reuse else '：')).strip()
    if not token and reuse:
        token = TOKEN.read_text().split('=', 1)[1].strip()
    require(re.fullmatch(r'[a-zA-Z0-9_.-]{20,256}', token), 'Token 格式错误')
    return setup_dns(name, port, old, ip, token)


def dns_plan(name, ip, token):
    def cf(path, **kwargs):
        return request('api.cloudflare.com', '/client/v4/zones' + path, token, **kwargs)
    labels = name.split('.')
    for i in range(len(labels)-1):
        zone = '.'.join(labels[i:])
        found = cf('?name=' + zone)
        if found:
            break
    require(len(found) == 1 and found[0]['status'] == 'active', '未匹配到唯一活动区域，请核对 Zone Read 权限')
    require(name != zone, '为保护主域名，请使用独立的节点子域名')
    base = '/' + found[0]['id'] + '/dns_records'
    def records():
        rows = cf(base + '?name=' + name + '&per_page=100')
        require(len(rows) < 100, '记录过多，需手动核对')
        return [r for r in rows if r['type'] in ('A', 'AAAA', 'CNAME')]
    rows = records()
    require(not rows or (len(rows)==1 and rows[0]['type']=='A'), '存在 CNAME、AAAA 或多条 A 记录，停止以防误改')
    target = dict(type='A', name=name, content=ip, proxied=False, ttl=1)
    def matches(items):
        return len(items)==1 and all(items[0].get(k)==v for k,v in target.items())
    action = '创建' if not rows else ('复用' if matches(rows) else '修改')
    # Re-read the record when executing. A different proxy flag or TTL also
    # constitutes an overwrite even if the IPv4 address did not change.
    snapshot = json.dumps([base, rows, target], sort_keys=True).encode()
    plan = dict(digest=hashlib.sha256(snapshot).hexdigest(),
                overwrite=action == '修改', oldIp=rows[0]['content'] if rows else '', proxied=bool(rows and rows[0]['proxied']))

    def apply():
        if action == '创建':
            cf(base, body=target, method='POST')
        elif action == '修改':
            cf(base + '/' + rows[0]['id'], body=target, method='PATCH')
        require(matches(records()), 'Cloudflare 回读校验未通过，检查 DNS 记录')
    return plan, apply


def doh_resolves(name, ip):
    """用 Cloudflare DoH 查询公网解析，绕开本机 resolver 的缓存延迟。"""
    try:
        conn = http.client.HTTPSConnection('cloudflare-dns.com', timeout=8)
        try:
            conn.request('GET', f'/dns-query?name={name}&type=A',
                         headers={'Accept': 'application/dns-json'})
            res = conn.getresponse()
            if res.status != 200:
                return False
            data = json.loads(res.read())
            table = {a.get('data') for a in data.get('Answer', []) if a.get('type') == 1}
            return table == {ip}
        finally:
            conn.close()
    except (OSError, ValueError, http.client.HTTPException):
        return False


def setup_dns(name, port, old, ip, token, panel=None, step=None):
    plan, apply = dns_plan(name, ip, token)
    if panel is None:
        action = '修改' if plan['overwrite'] else ('复用' if plan['oldIp'] else '创建')
        if plan['oldIp']:
            print('原 A 记录：', plan['oldIp'], '代理：', plan['proxied'])
        print(f'{action} {name} → {ip}，仅 DNS（公开源站 IP），TTL 自动。检测端口 {port}，不开放端口。')
        print('将本地保存 Token 用于续期。请确认这是节点专用域名，不能使用面板域名。')
        if action == '修改':
            require(input('确认覆盖请再次输入完整域名：').strip() == name, '已取消')
        else:
            require(input('确认继续？[y/N] ').lower()=='y', '已取消')
    else:
        require(panel['digest'] == plan['digest'], 'DNS 记录已变化，请重新确认')
        require(not plan['overwrite'] or panel.get('confirmation') == name, '覆盖记录需要确认完整子域名')
    apply()
    atomic(TOKEN, ('dns_cloudflare_api_token = ' + token + '\n').encode())
    cfg = dict(domain=name, port=port, ip=ip, email=old.get('email',''))
    atomic(CONF, json.dumps(cfg).encode())
    if step:
        step('resolve')
    for _ in range(36):
        local = False
        try:
            local = set(socket.gethostbyname_ex(name)[2]) == {ip}
        except socket.gaierror:
            pass
        if local or doh_resolves(name, ip):
            print('DNS 解析通过')
            return cfg
        time.sleep(5)
    print('Cloudflare 已确认记录，本机 DNS 缓存尚未更新。DNS-01 不依赖 A 记录，稍后请再检查解析。')
    return cfg


def compose():
    os.environ['TLS_STATE'] = str(STATE)
    docker = ['docker','compose'] if subprocess.run(['docker','compose','version'], capture_output=True).returncode == 0 else ['docker-compose']
    return docker + ['-p','threeui_tls','-f',str(COMPOSE)]


def certbot(cfg, mode, panel=None):
    require(TOKEN.is_file(), '请先执行 --dns')
    cmd = compose() + ['run','--rm','--no-deps','-T','certbot']
    name = cfg['domain']
    if mode in ('--renew','--test-renew'):
        args = ['renew','--cert-name',name,'--no-random-sleep-on-renew']
        if mode == '--test-renew':
            args += ['--dry-run']
    else:
        print('将使用 Let’s Encrypt 和 Cloudflare DNS-01。服务条款：https://letsencrypt.org/repository/')
        if panel is None:
            require(input('同意服务条款并申请证书？[y/N] ').lower()=='y', '未申请证书，DNS 配置保留')
            email = input('联系邮箱（可选，回车保留或跳过）：').strip() or cfg['email']
        else:
            email = panel['email'] or cfg['email']
        require(not email or re.fullmatch(r'[^\s@-][^\s@]*@[^\s@]+', email), '邮箱格式错误')
        cfg['email'] = email
        atomic(CONF,json.dumps(cfg).encode())
        args = ['certonly','--agree-tos','--keep-until-expiring','--dns-cloudflare',
                '--dns-cloudflare-credentials','/run/cloudflare.ini','--dns-cloudflare-propagation-seconds','60',
                '--cert-name',name,'-d',name]
        args += ['--email',email] if email else ['--register-unsafely-without-email']
    subprocess.run(cmd + args + ['--non-interactive'],check=True)


def fingerprint(pem):
    leaf = pem.split(b'-----END CERTIFICATE-----',1)[0] + b'-----END CERTIFICATE-----'
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf.decode())).hexdigest()


def validate(name, live):
    crt, key = live/'fullchain.pem', live/'privkey.pem'
    run('openssl','verify','-purpose','sslserver','-verify_hostname',name,'-untrusted',live/'chain.pem',live/'cert.pem')
    require(fingerprint(crt.read_bytes()) == fingerprint((live/'cert.pem').read_bytes()), '证书链首张证书不匹配')
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt,key,password='')
    return fingerprint(crt.read_bytes())


def probe(host, port, name):
    with socket.create_connection((host,port), timeout=3) as s:
        with ssl.create_default_context().wrap_socket(s,server_hostname=name) as tls:
            return hashlib.sha256(tls.getpeercert(True)).hexdigest()


def link(path, target):
    tmp = path.with_name('.'+path.name+'.tmp')
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp,path)


def node_info():
    # The private deployment and the repository compose file use different names.
    for container in ('3x-ui', '3xui_app'):
        result = subprocess.run(['docker', 'inspect', '--type', 'container', container], capture_output=True)
        if result.returncode == 0:
            info = json.loads(result.stdout)[0]
            if any(m['Destination'] == '/root/cert' and Path(m['Source']).resolve() == (ROOT/'cert').resolve()
                   for m in info['Mounts']):
                return info
    raise SetupError('找不到挂载本项目 cert 目录到 /root/cert 的 3x-ui 或 3xui_app 容器')


def deploy(cfg, live, out, step=None, strict=True):
    """部署证书并尝试做 TLS 握手校验。

    返回 (verified, notice)：verified 为 True 表示握手校验通过；未通过时
    notice 说明卡在哪里（本机防火墙/云安全组/入站）供面板提示。
    strict=True（命令行 --renew/--cert）仍按原样抛错，面板前置任务
    (strict=False) 则把提示写入任务并照常走完 8 个步骤。
    """
    name, port = cfg['domain'], cfg['port']
    expected = validate(name,live)
    # Keep existing per-domain paths valid. The fixed entry follows their
    # current link, so renewal and rollback switch both paths together.
    stable = out.parent / 'current'
    stable_target = f'{name}/current'
    has_stable_link = stable.is_symlink()
    if has_stable_link:
        require(os.readlink(stable) == stable_target, 'cert/current 指向其他位置，请先核对证书部署目录')
    else:
        require(not stable.exists(), 'cert/current 已存在，请先核对证书部署目录')
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = out/'current'
    old = os.readlink(current) if current.is_symlink() else None
    require(old is None or re.fullmatch('versions/[0-9a-f]{64}',old), '不识别的 current 链接，停止')
    target = 'versions/'+expected
    changed = old != target
    if changed:
        versions = out/'versions'
        versions.mkdir(exist_ok=True,mode=0o700)
        if not (out/target).exists():
            tmp = Path(tempfile.mkdtemp(dir=versions))
            for f in ('fullchain.pem','privkey.pem'):
                atomic(tmp/f,(live/f).read_bytes())
            os.rename(tmp,out/target)
        if old:
            link(out/'previous',old)
        link(current,target)
    if not has_stable_link:
        link(stable, stable_target)
    print('证书文件已验证，容器内路径：/root/cert/current/{fullchain.pem,privkey.pem}')
    if step:
        step('verify')
    # 先尝试放行本机防火墙；云安全组脚本改不了，只能提示。
    opened, hint = open_local_port(port)
    print(hint)
    cloud = f'请在云服务器控制台安全组放行 TCP {port}'
    info = node_info()
    if not info['State']['Running'] or not (info['HostConfig'].get('PortBindings') or {}).get(f'{port}/tcp'):
        print('节点未启动或端口尚未发布，跳过握手，不会启动/重启容器。')
        notice = (f'未能完成 TLS 握手校验：容器未运行或 Docker 未发布端口 {port}。'
                  f'{hint}；{cloud}，并在 docker-compose.yml 的 3xui 服务加 ports: - "{port}:{port}"'
                  f' 后执行 docker compose up -d。完成后再跑一次前置任务会自动校验。')
        print(notice)
        return False, notice
    end = time.monotonic()+120
    listen_end = time.monotonic()+15
    errors = 0
    silent = True
    while True:
        try:
            actual = probe('127.0.0.1',port,name)
            silent = False
            if actual == expected:
                print('TLS 握手、域名、信任链及 SHA-256 指纹校验通过')
                return True, ''
            errors = 0
        except ssl.SSLCertVerificationError:
            silent = False
            errors += 1
        except OSError:
            errors = 0
            # 本机端口连都连不上：说明容器内没有服务监听，继续等也不会通过
            if silent and time.monotonic() >= listen_end:
                break
        if time.monotonic() >= end:
            break
        time.sleep(2)
    if changed and old and errors >= 3:
        run('openssl','x509','-in',out/old/'fullchain.pem','-checkend','0','-noout')
        link(current,old)
        raise SetupError('连续证书校验失败，已切回未过期的旧文件；请检查服务实际证书')
    if strict:
        raise SetupError('120 秒内未确认新证书生效，未强制重启。检查节点监听和热加载，稍后执行 --verify')
    reason = (f'端口 {port} 本机尚无服务监听' if silent
              else f'端口 {port} 上的服务未在 120 秒内切到新证书')
    notice = (f'未能完成 TLS 握手校验（{reason}）。{hint}；{cloud}，'
              f'并在面板创建 {port} 端口入站（证书 /root/cert/current/fullchain.pem，'
              f'私钥 /root/cert/current/privkey.pem）。放行并建好入站后重新执行前置任务会自动校验。')
    print(notice)
    return False, notice


def schedule():
    require(re.fullmatch(r'/[a-zA-Z0-9_./-]+', str(ROOT)), '定时任务要求路径不含空格及特殊字符')
    job = f'17 3 * * * root /bin/bash {ROOT}/deploy/setup-domain.sh --renew >> {STATE}/logs/renew.log 2>&1 || /usr/bin/logger -p user.err -t threeui-tls "renewal or verification failed"\n'
    require(not CRON.exists() or CRON.read_text()==job, '定时任务已存在且内容不同，请手动核实')
    atomic(CRON,job.encode(),0o644)
    print('已配置每日 03:17（服务器时间）自动续期检查')


def main():
    ap=argparse.ArgumentParser(description='3X-UI DNS 与证书初始化；无参数时执行 DNS + 证书申请 + 自动续期配置')
    group=ap.add_mutually_exclusive_group()
    for opt, desc in [('check','环境检查'),('dns','配置 DNS / 更新 Token'),('cert','签发和部署'),('renew','检查续期并同步'),('test-renew','模拟续期'),('verify','实测本机节点 TLS'),('status','显示配置及证书日期')]:
        group.add_argument('--'+opt, dest='mode',action='store_const',const='--'+opt,help=desc)
    mode=ap.parse_args().mode
    require(os.geteuid()==0,'请使用 root 执行')
    os.umask(0o077)
    if mode=='--status':
        cfg=load_config()
        print('域名:',cfg.get('domain','尚未初始化'),'端口:',cfg.get('port',8443),'定时任务:',CRON.exists())
        if cfg:
            crt=ROOT/'cert'/domain_name(cfg['domain'])/'current/fullchain.pem'
            if crt.exists():
                print(run('openssl','x509','-in',crt,'-noout','-issuer','-dates','-fingerprint','-sha256').decode())
        return
    with state_lock():
        execute(mode, load_config())


def load_config():
    return json.loads(CONF.read_text()) if CONF.exists() else {}


def state_lock():
    for d in (STATE, STATE/'secrets', STATE/'work', STATE/'config', STATE/'logs'):
        d.mkdir(exist_ok=True, mode=0o700)
        d.chmod(0o700)
    lock = (STATE/'.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise
    return lock


def _quiet(args, env=None):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=env).returncode


def _cmd(args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=15)


def open_local_port(port):
    """尝试放行宿主机防火墙端口，返回 (是否已放行, 说明)。

    云安全组无凭据无法自动修改，放行不了时返回说明供提示用户。
    """
    try:
        if shutil.which('ufw'):
            status = _cmd(['ufw', 'status'])
            if status.returncode == 0 and 'Status: active' in status.stdout:
                if _quiet(['ufw', 'allow', f'{port}/tcp']) == 0:
                    return True, f'已通过 ufw 放行 {port}/tcp'
                return False, f'ufw 放行 {port}/tcp 失败，请手动放行本机防火墙'
        if shutil.which('firewall-cmd'):
            if _quiet(['firewall-cmd', '--state']) == 0:
                ok = _quiet(['firewall-cmd', '--permanent', f'--add-port={port}/tcp']) == 0
                if ok and _quiet(['firewall-cmd', '--reload']) == 0:
                    return True, f'已通过 firewalld 放行 {port}/tcp'
                return False, f'firewalld 放行 {port}/tcp 失败，请手动放行本机防火墙'
        if shutil.which('iptables'):
            rules = _cmd(['iptables', '-S', 'INPUT'])
            if rules.returncode == 0:
                policy = re.search(r'-P INPUT (?:DROP|REJECT)', rules.stdout)
                allowed = re.search(r'-A INPUT .*--dport %d\b.*-j ACCEPT' % port, rules.stdout)
                if policy and not allowed:
                    return False, f'本机 iptables INPUT 默认拒绝且未放行 {port}/tcp，请手动放行'
        return False, f'未检测到启用的本机防火墙（ufw/firewalld/iptables 限制规则），无需本机放行 {port}/tcp'
    except Exception:
        return False, f'无法检测或放行本机防火墙 {port}/tcp，请确认本机防火墙已放行'


def package_manager():
    for kind, exe in (('apt', 'apt-get'), ('dnf', 'dnf'), ('yum', 'yum'), ('apk', 'apk')):
        if shutil.which(exe):
            return kind
    return None


# 各发行版里同一能力的候选包名，按顺序尝试
PACKAGES = {
    'openssl': {'apt': ('openssl',), 'dnf': ('openssl',), 'yum': ('openssl',), 'apk': ('openssl',)},
    'docker': {'apt': ('docker.io',), 'dnf': ('docker', 'moby-engine'), 'yum': ('docker',), 'apk': ('docker',)},
    'compose': {'apt': ('docker-compose-plugin', 'docker-compose'),
                'dnf': ('docker-compose-plugin', 'docker-compose'),
                'yum': ('docker-compose-plugin', 'docker-compose'),
                'apk': ('docker-cli-compose', 'docker-compose')},
    'cron': {'apt': ('cron',), 'dnf': ('cronie',), 'yum': ('cronie',), 'apk': ('busybox',)},
}


def install_packages(names):
    """用宿主机包管理器安装第一个可用候选包，失败时刷新索引重试一次。"""
    pm = package_manager()
    require(pm, '未找到受支持的包管理器，无法自动安装：' + '、'.join(names))
    install = {'apt': ['apt-get', 'install', '-y', '-qq', '--no-install-recommends'],
               'dnf': ['dnf', 'install', '-y', '-q'],
               'yum': ['yum', 'install', '-y', '-q'],
               'apk': ['apk', 'add', '--no-cache']}[pm]
    refresh = {'apt': ['apt-get', 'update', '-qq'], 'dnf': ['dnf', 'makecache', '-q'],
               'yum': ['yum', 'makecache', '-q'], 'apk': None}[pm]
    env = dict(os.environ, DEBIAN_FRONTEND='noninteractive')
    for attempt in (0, 1):
        for candidate in names:
            if _quiet(install + [candidate], env) == 0:
                print('已自动安装：' + candidate)
                return
        if attempt == 0 and refresh:
            _quiet(refresh, env)
        else:
            break
    raise SetupError('自动安装失败，请手动安装：' + ' 或 '.join(names))


def compose_ready():
    if subprocess.run(['docker', 'compose', 'version'], capture_output=True).returncode == 0:
        return True
    return shutil.which('docker-compose') is not None


def cron_unit():
    for unit in ('cron', 'crond', 'cronie'):
        if subprocess.run(['systemctl', 'is-active', '--quiet', unit]).returncode == 0:
            return unit
    return None


def ensure_environment():
    """环境步骤：缺什么就自动装什么，装不了的才报错。"""
    require(shutil.which('systemctl'), '缺少 systemctl，请确认宿主机使用 systemd')
    pm = package_manager()
    for tool in ('openssl', 'docker'):
        if shutil.which(tool):
            continue
        require(pm, '缺少 ' + tool + '，且未找到受支持的包管理器')
        install_packages(PACKAGES[tool][pm])
        require(shutil.which(tool), '无法安装 ' + tool + '，请手动安装')
    if _quiet(['docker', 'info']) != 0:
        _quiet(['systemctl', 'enable', '--now', 'docker'])
        require(_quiet(['docker', 'info']) == 0, 'Docker 服务未运行且无法自动启动，请检查 docker 服务')
    if not compose_ready():
        require(pm, '缺少 Docker Compose，且未找到受支持的包管理器')
        install_packages(PACKAGES['compose'][pm])
        require(compose_ready(), '无法安装 Docker Compose，请手动安装')
    if cron_unit() is None:
        # 已安装但没起来的情况：先尝试直接启动
        for unit in ('cron', 'crond', 'cronie'):
            if _quiet(['systemctl', 'enable', '--now', unit]) == 0:
                break
        if cron_unit() is None:
            require(pm, '缺少定时服务 cron，且未找到受支持的包管理器')
            install_packages(PACKAGES['cron'][pm])
            for unit in ('cron', 'crond', 'cronie'):
                _quiet(['systemctl', 'enable', '--now', unit])
        require(cron_unit() is not None, '无法安装或启动定时服务 cron，请手动安装')
    run(*compose(), 'config', '-q')


def execute(mode, cfg, panel=None, step=None):
    ensure_environment()
    info = node_info()
    port=cfg.get('port',8443)
    if panel is not None:
        port = panel['port']
    elif mode in (None,'--dns'):
        port=int(input(f'节点 TCP 端口 [{port}]：') or port)
    require(1 <= port <= 65535,'端口不合法')
    if mode in (None,'--dns','--check') and not (info['HostConfig'].get('PortBindings') or {}).get(f'{port}/tcp'):
        with socket.socket() as s:
            s.bind(('',port))
    print('Docker、Compose、cron 和证书挂载检查通过，端口',port)
    if mode=='--check': return
    if panel is not None:
        step('dns')
        cfg = setup_dns(panel['domain'], port, cfg, panel['ip'], panel['token'], panel, step)
    elif mode in (None,'--dns'):
        name=domain_name(cfg['domain'] if cfg else input('节点完整域名：'))
        cfg=interactive_dns(name,port,cfg)
        if mode=='--dns': return
    require(cfg,'请先执行初始化')
    name=domain_name(cfg['domain'])
    live=STATE/'config/live'/name
    out=ROOT/'cert'/name
    if mode=='--verify':
        expected=validate(name,live)
        require(probe('127.0.0.1',port,name)==expected,'实际服务证书与 Certbot 最新证书不同')
        print('本机 TLS 握手及证书指纹一致')
        return True, ''
    if step:
        step('issue')
    certbot(cfg, mode, panel)
    if mode=='--test-renew': return
    if step:
        step('schedule')
    if mode!='--renew': schedule()
    if step:
        step('deploy')
    # 面板前置任务(strict=False)在端口未放行/未建入站时给出提示但仍走完 8 步；
    # 命令行续期任务(strict=True)保持严格报错，避免静默漏报。
    verified, notice = deploy(cfg, live, out, step, strict=panel is None)
    if step:
        step('dryRun')
    if mode!='--renew':
        print('开始模拟续期，失败不影响已签发的正式证书')
        certbot(cfg,'--test-renew')
    return verified, notice


if __name__=='__main__':
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print('操作未完成：',str(exc) or type(exc).__name__,file=sys.stderr)
        sys.exit(1)
