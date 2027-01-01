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

import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', 'www'))
DEFAULT_PORT = 3878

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
        header = self.headers.get('Range')
        if header and header.strip().lower().startswith('bytes='):
            if self.send_range(header):
                return
        super().do_GET()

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
