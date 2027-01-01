#!/usr/bin/env python3
"""Tailfin 静态站点服务，只用 Python 标准库。

浏览器只把 HTTPS 或 localhost 当安全上下文，HTTP 下拿不到 navigator.gpu，
Tailfin 会直接停在「需要 WebGPU」的提示页。所以这里默认起 TLS：

1. 首次启动优先用 openssl 按本机 IP 生成自签名证书，放在程序数据目录的 cert/ 下；
2. 没有 openssl 或生成失败时，退回包里自带的证书；
3. 两者都没有才降级成 HTTP（此时页面会提示改用 HTTPS 打开）。

同时在「端口 + 1」上再起一个明文 HTTP 监听，专门给 Lucky 这类反向代理当上游用：
反代自己带正规证书，上游走 http 就够，不用去关证书校验。

用法：python3 server.py <端口> [证书目录] [--http]
明文反代端口可用环境变量 TAILFIN_HTTP_PORT 指定，设 0 关闭。
"""

import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', 'www'))
DEFAULT_PORT = 3878
USER_AGENT = 'Tailfin-fnOS/0.3 (+https://github.com/liangleionline/tailfin)'
TILE_MAX_BYTES = 8 * 1024 * 1024
UPSTREAM_TIMEOUT = 20

PROVIDERS = {
    'dem': 'https://s3.amazonaws.com/elevation-tiles-prod/',
    'dem-alt': 'https://elevation-tiles-prod.s3.amazonaws.com/',
    'imagery': 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/',
    'imagery-alt': (
        'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2021_3857/default/GoogleMapsCompatible/'
    ),
    'night': (
        'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/VIIRS_Night_Lights/default/'
        '2016-01-01/GoogleMapsCompatible_Level8/'
    ),
}

MIME = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.map': 'application/json; charset=utf-8',
    '.webmanifest': 'application/manifest+json; charset=utf-8',
    '.txt': 'text/plain; charset=utf-8',
    '.xml': 'application/xml; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.avif': 'image/avif',
    '.gif': 'image/gif',
    '.ico': 'image/x-icon',
    '.wasm': 'application/wasm',
    '.glb': 'model/gltf-binary',
    '.gltf': 'model/gltf+json',
    '.ktx2': 'image/ktx2',
    '.hdr': 'image/vnd.radiance',
    '.bin': 'application/octet-stream',
    '.mp3': 'audio/mpeg',
    '.ogg': 'audio/ogg',
    '.wav': 'audio/wav',
    '.mp4': 'video/mp4',
    '.woff2': 'font/woff2',
    '.woff': 'font/woff',
    '.ttf': 'font/ttf',
    '.otf': 'font/otf',
}


def env_int(name, default, low, high):
    raw = ''.join(ch for ch in os.environ.get(name, '') if ch.isdigit())
    value = int(raw) if raw else default
    return max(low, min(high, value))


TILE_SOURCE = (os.environ.get('TAILFIN_TILE_SOURCE') or 'auto').strip().lower()
if TILE_SOURCE not in ('auto', 'direct', 'proxy'):
    TILE_SOURCE = 'auto'
TILE_CACHE_MB = env_int('TAILFIN_TILE_CACHE_MB', 2048, 64, 20000)
CACHE_MAX_BYTES = TILE_CACHE_MB * 1024 * 1024
CACHE_DIR = os.environ.get('TAILFIN_CACHE_DIR') or os.path.join(HERE, 'cache')

LOCKS = {}
LOCKS_GUARD = threading.Lock()
TRIM_GUARD = threading.Lock()


def cache_paths(digest):
    bucket = os.path.join(CACHE_DIR, digest[:2])
    return os.path.join(bucket, digest + '.bin'), os.path.join(bucket, digest + '.json')


def cache_lock(digest):
    with LOCKS_GUARD:
        lock = LOCKS.get(digest)
        if lock is None:
            lock = threading.Lock()
            LOCKS[digest] = lock
        return lock


def read_cache(digest):
    data_path, meta_path = cache_paths(digest)
    try:
        with open(data_path, 'rb') as handle:
            body = handle.read()
        with open(meta_path, 'r', encoding='utf-8') as handle:
            ctype = json.load(handle).get('ctype') or 'application/octet-stream'
    except (OSError, ValueError, AttributeError):
        return None, None
    try:
        os.utime(data_path)
    except OSError:
        pass
    return body, ctype


def trim_cache():
    if not TRIM_GUARD.acquire(blocking=False):
        return
    try:
        entries = []
        total = 0
        for root, _, names in os.walk(CACHE_DIR):
            for name in names:
                if not name.endswith('.bin'):
                    continue
                path = os.path.join(root, name)
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                entries.append((stat.st_mtime, stat.st_size, path))
                total += stat.st_size
        if total <= CACHE_MAX_BYTES:
            return
        entries.sort()
        for _, size, path in entries:
            if total <= CACHE_MAX_BYTES * 9 // 10:
                break
            try:
                os.remove(path)
                os.remove(path[:-4] + '.json')
            except OSError:
                continue
            total -= size
    finally:
        TRIM_GUARD.release()


def write_cache(digest, body, ctype):
    data_path, meta_path = cache_paths(digest)
    try:
        os.makedirs(os.path.dirname(data_path), exist_ok=True)
        data_tmp = data_path + '.tmp'
        with open(data_tmp, 'wb') as handle:
            handle.write(body)
        os.replace(data_tmp, data_path)
        meta_tmp = meta_path + '.tmp'
        with open(meta_tmp, 'w', encoding='utf-8') as handle:
            json.dump({'ctype': ctype}, handle)
        os.replace(meta_tmp, meta_path)
    except OSError:
        return
    trim_cache()


def fetch_upstream(url):
    request = urllib.request.Request(
        url,
        headers={
            'User-Agent': USER_AGENT,
            'Accept': 'image/png,image/jpeg,image/webp,*/*',
            'Accept-Language': 'en-US,en;q=0.8',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
            status = response.status
            ctype = response.headers.get('Content-Type') or 'application/octet-stream'
            body = response.read(TILE_MAX_BYTES + 1)
    except urllib.error.HTTPError as error:
        return error.code, 'text/plain; charset=utf-8', b''
    except (urllib.error.URLError, OSError, ValueError):
        return 0, 'text/plain; charset=utf-8', b''
    if len(body) > TILE_MAX_BYTES:
        return 0, 'text/plain; charset=utf-8', b''
    return status, ctype, body


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def guess_type(self, path):
        ext = os.path.splitext(str(path))[1].lower()
        return MIME.get(ext) or super().guess_type(path)

    def translate_path(self, path):
        path = path.split('?', 1)[0].split('#', 1)[0]
        parts = [p for p in path.split('/') if p and p not in ('.', '..')]
        target = os.path.join(ROOT, *parts) if parts else os.path.join(ROOT, 'index.html')
        if os.path.isdir(target):
            target = os.path.join(target, 'index.html')
        if not os.path.isfile(target):
            target = os.path.join(ROOT, 'index.html')
        return target

    def end_headers(self):
        if not getattr(self, 'own_cache_headers', False):
            name = self.path.split('?', 1)[0]
            if name.endswith(('.html', '/')) or name == '':
                self.send_header('Cache-Control', 'no-cache')
            else:
                self.send_header('Cache-Control', 'public, max-age=604800')
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('X-Content-Type-Options', 'nosniff')
        super().end_headers()

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        name = self.path.split('?', 1)[0]
        if name == '/app-config.json':
            self.send_config()
            return
        if name.startswith('/tiles/'):
            self.send_tile()
            return
        header = self.headers.get('Range')
        if not (header and header.strip().lower().startswith('bytes=')):
            target = self.translate_path(self.path)
            if os.path.basename(target) == 'index.html':
                self.send_index(target)
                return
        if header and header.strip().lower().startswith('bytes='):
            if self.send_range(header):
                return
        super().do_GET()

    def send_config(self):
        body = json.dumps(
            {
                'tileSource': TILE_SOURCE,
                'tileCacheMB': TILE_CACHE_MB,
                'relayPath': '/tiles/',
                'providers': sorted(PROVIDERS),
            },
            ensure_ascii=False,
        ).encode('utf-8')
        self.own_cache_headers = True
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_index(self, target):
        try:
            with open(target, 'rb') as handle:
                html = handle.read()
        except OSError:
            self.send_error(404)
            return
        tag = (
            '<script>window.__TAILFIN_TILE_SOURCE__=%s;</script>' % json.dumps(TILE_SOURCE)
        ).encode('utf-8')
        marker = b'</head>'
        html = html.replace(marker, tag + marker, 1) if marker in html else tag + html
        self.own_cache_headers = True
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(html)))
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(html)

    def send_tile(self):
        parts = urllib.parse.urlsplit(self.path)
        segments = [urllib.parse.unquote(part) for part in parts.path.split('/') if part]
        if len(segments) < 3 or segments[0] != 'tiles':
            self.send_error(404)
            return
        base = PROVIDERS.get(segments[1])
        if base is None:
            self.send_error(404)
            return
        rest = '/'.join(segments[2:])
        if '..' in rest or '\\' in rest or len(rest) > 512 or len(parts.query) > 256:
            self.send_error(400)
            return
        upstream = base + rest
        if parts.query:
            upstream += '?' + parts.query
        digest = hashlib.sha1(upstream.encode('utf-8')).hexdigest()
        hit = True
        with cache_lock(digest):
            body, ctype = read_cache(digest)
            if body is None:
                hit = False
                status, ctype, body = fetch_upstream(upstream)
                if status == 0:
                    self.send_error(502, 'upstream tile fetch failed')
                    return
                if status != 200 or not body:
                    self.own_cache_headers = True
                    self.send_response(status)
                    self.send_header('Content-Type', ctype)
                    self.send_header('Content-Length', '0')
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    return
                write_cache(digest, body, ctype)
        self.own_cache_headers = True
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'public, max-age=604800')
        self.send_header('X-Tailfin-Cache', 'hit' if hit else 'miss')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_range(self, header):
        target = self.translate_path(self.path)
        try:
            size = os.path.getsize(target)
            mtime = int(os.path.getmtime(target))
        except OSError:
            return False
        spec = header.split('=', 1)[1].split(',', 1)[0].strip()
        first, _, last = spec.partition('-')
        try:
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            else:
                start = max(size - int(last), 0)
                end = size - 1
        except ValueError:
            return False
        if start < 0 or start >= size:
            self.send_response(416)
            self.send_header('Content-Range', 'bytes */%d' % size)
            self.send_header('Content-Length', '0')
            super().end_headers()
            return True
        end = min(end, size - 1)
        length = end - start + 1
        self.send_response(206)
        self.send_header('Content-Type', self.guess_type(target))
        self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        self.send_header('Content-Length', str(length))
        self.send_header('Last-Modified', self.date_time_string(mtime))
        super().end_headers()
        remaining = length
        with open(target, 'rb') as handle:
            handle.seek(start)
            while remaining > 0:
                chunk = handle.read(min(262144, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)
        return True


def host_ips():
    ips = []
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            ips.append(ip)
    except OSError:
        pass
    try:
        out = subprocess.run(['hostname', '-I'], capture_output=True, text=True, timeout=5).stdout
        ips.extend(out.split())
    except (OSError, subprocess.SubprocessError):
        pass
    seen = []
    for ip in ips:
        if ip and ip not in seen and not ip.startswith('127.'):
            seen.append(ip)
    seen.append('127.0.0.1')
    return seen


def cert_paths(cert_dir):
    return os.path.join(cert_dir, 'cert.pem'), os.path.join(cert_dir, 'key.pem')


def ensure_cert(cert_dir):
    cert, key = cert_paths(cert_dir)
    if os.path.isfile(cert) and os.path.isfile(key):
        return cert, key
    os.makedirs(cert_dir, exist_ok=True)
    openssl = shutil.which('openssl')
    if openssl:
        sans = ['IP:%s' % ip for ip in host_ips()] + ['DNS:localhost', 'DNS:tailfin.local']
        command = [
            openssl,
            'req',
            '-x509',
            '-newkey',
            'rsa:2048',
            '-sha256',
            '-days',
            '3650',
            '-nodes',
            '-keyout',
            key,
            '-out',
            cert,
            '-subj',
            '/CN=tailfin',
            '-addext',
            'subjectAltName=%s' % ','.join(sans),
        ]
        try:
            subprocess.run(command, capture_output=True, timeout=60, check=True)
        except (OSError, subprocess.SubprocessError):
            pass
    if not (os.path.isfile(cert) and os.path.isfile(key)):
        bundled_cert, bundled_key = cert_paths(HERE)
        if not (os.path.isfile(bundled_cert) and os.path.isfile(bundled_key)):
            return None, None
        shutil.copyfile(bundled_cert, cert)
        shutil.copyfile(bundled_key, key)
    try:
        os.chmod(key, 0o600)
    except OSError:
        pass
    return cert, key


def make_server(port):
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    server.daemon_threads = True
    return server


def start_plain(port):
    try:
        server = make_server(port)
    except OSError as error:
        print('plain HTTP port %d unavailable: %s' % (port, error), file=sys.stderr, flush=True)
        return
    print('Tailfin serving %s on http://0.0.0.0:%d (reverse proxy)' % (ROOT, port), flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def serve(port, cert_dir, http_only, proxy_port=None):
    if not os.path.isfile(os.path.join(ROOT, 'index.html')):
        print('index.html not found in %s' % ROOT, file=sys.stderr)
        return 2

    httpd = make_server(port)
    scheme = 'http'
    if not http_only:
        cert, key = ensure_cert(cert_dir)
        if cert and key:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
            scheme = 'https'
        else:
            print('no certificate, falling back to plain HTTP', file=sys.stderr)
    print('Tailfin serving %s on %s://0.0.0.0:%d' % (ROOT, scheme, port), flush=True)
    print(
        'Tailfin tile source %s, relay /tiles/, cache %s (%d MB)'
        % (TILE_SOURCE, CACHE_DIR, TILE_CACHE_MB),
        flush=True,
    )

    extra = port + 1 if proxy_port is None else proxy_port
    if extra and extra != port:
        start_plain(extra)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv):
    port = DEFAULT_PORT
    cert_dir = os.path.join(HERE, 'cert')
    http_only = '--http' in argv[1:]
    for arg in argv[1:]:
        if arg.isdigit():
            port = int(arg)
        elif not arg.startswith('--'):
            cert_dir = arg
    proxy_port = os.environ.get('TAILFIN_HTTP_PORT')
    proxy_port = int(proxy_port) if proxy_port and proxy_port.isdigit() else None
    return serve(port, cert_dir, http_only, proxy_port)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
