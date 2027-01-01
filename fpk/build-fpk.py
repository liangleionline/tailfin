#!/usr/bin/env python3
"""把 Tailfin 的前端产物打成飞牛 fnOS 可安装的 .fpk。

产物结构对照真实 fpk（tar.gz）：
  app.tgz + cmd/* + wizard/* + config/privilege + config/resource + ICON.PNG + ICON_256.PNG + manifest
其中 app.tgz 又是 tar.gz，解包后即 ${TRIM_APPDEST}（app 目录下的内容）。
manifest 的 checksum 是 app.tgz 的 MD5，缺了它安装时会报「解压 app.tgz 失败」。

用法（先跑 pnpm build 生成 dist，再执行本脚本）：
  python3 fpk/build-fpk.py
  python3 fpk/build-fpk.py --skip-copy   复用已同步的 app/www
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile

FPK_DIR = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(FPK_DIR)
WEB_SRC = os.path.join(REPO, 'dist')
WEB_DST = os.path.join(FPK_DIR, 'app', 'www')
OUT_DIR = os.path.join(FPK_DIR, 'dist')
MTIME = 1790000000


def read_manifest_text():
    with open(os.path.join(FPK_DIR, 'manifest'), 'r', encoding='utf-8') as handle:
        lines = [line.rstrip() for line in handle if line.strip()]
    return [line for line in lines if not line.strip().startswith('checksum')]


def manifest_value(lines, key):
    for line in lines:
        if '=' in line and line.split('=', 1)[0].strip() == key:
            return line.split('=', 1)[1].strip()
    return ''


def sync_web():
    if not os.path.isdir(WEB_SRC):
        sys.exit('缺少构建产物 dist/，先执行 pnpm build')
    if not os.path.isfile(os.path.join(WEB_SRC, 'index.html')):
        sys.exit('dist/index.html 不存在，构建似乎没跑完')
    shutil.rmtree(WEB_DST, ignore_errors=True)
    shutil.copytree(WEB_SRC, WEB_DST)
    total = sum(
        os.path.getsize(os.path.join(root, name))
        for root, _, names in os.walk(WEB_DST)
        for name in names
    )
    print('sync     dist -> app/www (%.1f MB)' % (total / 1024 / 1024))


def add_bytes(tar, arcname, data, mode):
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = MTIME
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    tar.addfile(info, io.BytesIO(data))


def add_dir(tar, arcname):
    info = tarfile.TarInfo(arcname)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.mtime = MTIME
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    tar.addfile(info)


def gzipped(raw, name):
    buf = io.BytesIO()
    with gzip.GzipFile(filename=name, mode='wb', fileobj=buf, mtime=MTIME, compresslevel=9) as handle:
        handle.write(raw)
    return buf.getvalue()


def build_app_tgz():
    app_dir = os.path.join(FPK_DIR, 'app')
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w', format=tarfile.GNU_FORMAT) as tar:
        for root, dirs, files in os.walk(app_dir):
            dirs.sort()
            rel_root = os.path.relpath(root, app_dir).replace('\\', '/')
            if rel_root != '.':
                add_dir(tar, rel_root)
            for name in sorted(files):
                rel = name if rel_root == '.' else rel_root + '/' + name
                with open(os.path.join(root, name), 'rb') as handle:
                    data = handle.read()
                mode = 0o755 if name in ('server.py', 'index.cgi') else 0o600 if name == 'key.pem' else 0o644
                add_bytes(tar, rel, data, mode)
    return gzipped(payload.getvalue(), 'app.tgz')


def build_outer(app_tgz, manifest_lines, checksum):
    outer = io.BytesIO()
    with tarfile.open(fileobj=outer, mode='w', format=tarfile.GNU_FORMAT) as tar:
        add_bytes(tar, 'app.tgz', app_tgz, 0o644)
        add_dir(tar, 'cmd')
        cmd_dir = os.path.join(FPK_DIR, 'cmd')
        for name in sorted(os.listdir(cmd_dir)):
            path = os.path.join(cmd_dir, name)
            if os.path.isfile(path):
                with open(path, 'rb') as handle:
                    data = handle.read().replace(b'\r\n', b'\n')
                add_bytes(tar, 'cmd/' + name, data, 0o755)
        wizard_dir = os.path.join(FPK_DIR, 'wizard')
        if os.path.isdir(wizard_dir):
            add_dir(tar, 'wizard')
            for name in sorted(os.listdir(wizard_dir)):
                path = os.path.join(wizard_dir, name)
                if os.path.isfile(path):
                    with open(path, 'rb') as handle:
                        data = handle.read().replace(b'\r\n', b'\n')
                    add_bytes(tar, 'wizard/' + name, data, 0o644)
        add_dir(tar, 'config')
        for name in ('privilege', 'resource'):
            with open(os.path.join(FPK_DIR, 'config', name), 'rb') as handle:
                add_bytes(tar, 'config/' + name, handle.read(), 0o644)
        for name in ('ICON.PNG', 'ICON_256.PNG'):
            with open(os.path.join(FPK_DIR, name), 'rb') as handle:
                add_bytes(tar, name, handle.read(), 0o644)
        text = '\n'.join(manifest_lines + ['checksum = ' + checksum]) + '\n'
        add_bytes(tar, 'manifest', text.encode('utf-8'), 0o644)
    return gzipped(outer.getvalue(), 'tailfin.fpk')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-copy', action='store_true', help='复用已同步的 app/www')
    args = parser.parse_args()

    if not args.skip_copy:
        sync_web()

    lines = read_manifest_text()
    version = manifest_value(lines, 'version') or '0.0.0'
    app_tgz = build_app_tgz()
    checksum = hashlib.md5(app_tgz).hexdigest()
    package = build_outer(app_tgz, lines, checksum)

    os.makedirs(OUT_DIR, exist_ok=True)
    out = os.path.join(OUT_DIR, 'tailfin-%s.fpk' % version)
    with open(out, 'wb') as handle:
        handle.write(package)

    meta = {
        'appname': manifest_value(lines, 'appname'),
        'version': version,
        'service_port': manifest_value(lines, 'service_port'),
        'platform': manifest_value(lines, 'platform'),
        'checksum': checksum,
        'size': len(package),
    }
    print('app.tgz  md5 = %s (%.1f MB)' % (checksum, len(app_tgz) / 1024 / 1024))
    print('built    %s (%.1f MB)' % (out, len(package) / 1024 / 1024))
    print(json.dumps(meta, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
