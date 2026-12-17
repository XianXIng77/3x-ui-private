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
    for _ in range(12):
        try:
            if set(socket.gethostbyname_ex(name)[2]) == {ip}:
                print('DNS 解析通过')
                return cfg
        except socket.gaierror:
            pass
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


def deploy(cfg, live, out, step=None):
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
    info = node_info()
    if not info['State']['Running'] or not (info['HostConfig'].get('PortBindings') or {}).get(f'{port}/tcp'):
        print('节点未启动或端口尚未发布，跳过握手，不会启动/重启容器。配置入站后执行 --verify。')
        return False
    end = time.monotonic()+120
    errors = 0
    while True:
        try:
            actual = probe('127.0.0.1',port,name)
            if actual == expected:
                print('TLS 握手、域名、信任链及 SHA-256 指纹校验通过')
                return True
            errors = 0
        except ssl.SSLCertVerificationError:
            errors += 1
        except OSError:
            errors = 0
        if time.monotonic() >= end:
            if changed and old and errors >= 3:
                run('openssl','x509','-in',out/old/'fullchain.pem','-checkend','0','-noout')
                link(current,old)
                raise SetupError('连续证书校验失败，已切回未过期的旧文件；请检查服务实际证书')
            raise SetupError('120 秒内未确认新证书生效，未强制重启。检查节点监听和热加载，稍后执行 --verify')
        time.sleep(2)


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


def execute(mode, cfg, panel=None, step=None):
    for util in ('openssl','docker','systemctl'):
        require(shutil.which(util), '缺少 '+util)
    run('docker','info')
    run(*compose(),'config','-q')
    run('systemctl','is-active','--quiet','cron')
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
        return
    if step:
        step('issue')
    certbot(cfg, mode, panel)
    if mode=='--test-renew': return
    if step:
        step('schedule')
    if mode!='--renew': schedule()
    if step:
        step('deploy')
    verified = deploy(cfg, live, out, step)
    if step:
        step('dryRun', skipped=not verified)
    if mode!='--renew':
        print('开始模拟续期，失败不影响已签发的正式证书')
        certbot(cfg,'--test-renew')
    return verified


if __name__=='__main__':
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        print('操作未完成：',str(exc) or type(exc).__name__,file=sys.stderr)
        sys.exit(1)
