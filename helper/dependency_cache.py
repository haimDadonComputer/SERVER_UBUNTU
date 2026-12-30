"""Reuse verified npm outputs from the same project's last successful release."""
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import stat
import subprocess
import tempfile

MODULES = 'node_modules'
BROWSERS = '.cache/puppeteer'
INSTALL_HOOKS = {'preinstall','install','postinstall','prepublish','preprepare','prepare','postprepare','dependencies'}
CONFIG = ('package.json','package-lock.json','npm-shrinkwrap.json','.npmrc','binding.gyp',
          '.puppeteerrc','.puppeteerrc.json','.puppeteerrc.yaml','.puppeteerrc.yml',
          '.puppeteerrc.js','.puppeteerrc.cjs','.puppeteerrc.mjs',
          'puppeteer.config.js','puppeteer.config.cjs','puppeteer.config.mjs')


def toolchain():
    node = subprocess.check_output(['node','-p','JSON.stringify(process.versions)'], cwd='/', timeout=15)
    npm = subprocess.check_output(['npm','--version'], cwd='/', timeout=15)
    return [node.decode().strip(), npm.decode().strip(), platform.machine(), platform.libc_ver()]


def cache_key(target, config, build_env):
    """Install hooks, workspaces and local packages can depend on arbitrary source files."""
    lock = target/'npm-shrinkwrap.json'
    if not lock.is_file():
        lock = target/'package-lock.json'
    if not lock.is_file() or any((target/name).is_symlink() for name in CONFIG):
        return None
    if any(os.path.lexists(target/name) for name in (MODULES,BROWSERS,'binding.gyp')) or (target/'.cache').is_symlink():
        return None
    package = json.loads((target/'package.json').read_text())
    if not isinstance(package,dict) or package.get('workspaces') or INSTALL_HOOKS.intersection(package.get('scripts') or {}):
        return None
    manifest = json.loads(lock.read_text())
    packages = manifest.get('packages') if isinstance(manifest,dict) else None
    if not isinstance(packages,dict) or '' not in packages:
        return None
    for name,entry in packages.items():
        if name and (not isinstance(entry,dict) or entry.get('link') or not entry.get('integrity')
                     or str(entry.get('resolved','')).startswith(('file:','git+'))
                     or not name.startswith('node_modules/')):
            return None
    files = {name:hashlib.sha256((target/name).read_bytes()).hexdigest()
             for name in CONFIG if (target/name).is_file()}
    for path in (pathlib.Path.home()/'.npmrc',pathlib.Path('/etc/npmrc')):
        if path.is_file():
            files[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    env = {k:v for k,v in os.environ.items() if k.upper().startswith(('NPM_CONFIG_','PUPPETEER_','NODE_'))}
    inputs = [1,str(target.parent.resolve()),files,config,build_env,env,toolchain()]
    return hashlib.sha256(json.dumps(inputs,sort_keys=True).encode()).hexdigest()


def fingerprint(root, browsers):
    """Include relative paths, executable bits and symlink destinations. Never follow links."""
    digest = hashlib.sha256()
    def visit(path, base):
        info = path.lstat()
        name = str(path.relative_to(root))
        if stat.S_ISLNK(info.st_mode):
            link = os.readlink(path)
            if path == base or os.path.isabs(link) or not path.resolve(strict=True).is_relative_to(base):
                raise ValueError('Unsafe dependency link')
            item = [name,'link',link]
        elif stat.S_ISDIR(info.st_mode):
            item = [name,'dir']
            for child in sorted(path.iterdir()):
                visit(child, base)
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            with path.open('rb') as stream:
                item = [name,'file',bool(info.st_mode & 0o111),hashlib.file_digest(stream,'sha256').hexdigest()]
        else:
            raise ValueError('Unsupported dependency file')
        digest.update(json.dumps(item).encode()+b'\n')
    for folder in ([MODULES,BROWSERS] if browsers else [MODULES]):
        base = root/folder
        if not base.is_dir() or base.is_symlink() or base.resolve()!=base:
            raise ValueError('Unsafe dependency root')
        visit(base,base)
    return digest.hexdigest()


def restore(target, record, key):
    if not key or record.get('key') != key:
        return False
    release = record.get('release','')
    if not re.fullmatch(r'\d+-[a-f0-9]{10}',release):
        return False
    source = target.parent/release
    browsers = record.get('browsers') is True
    with tempfile.TemporaryDirectory(dir=target.parent,prefix='.deps-') as tmp:
        stage = pathlib.Path(tmp)
        for folder in ([MODULES,BROWSERS] if browsers else [MODULES]):
            origin = source/folder
            if origin.resolve(strict=True)!=origin:
                return False
            shutil.copytree(origin,stage/folder,symlinks=True,copy_function=shutil.copy)
        if fingerprint(stage,browsers)!=record.get('digest'):
            return False
        if browsers:
            (target/'.cache').mkdir(exist_ok=True)
            (stage/BROWSERS).rename(target/BROWSERS)
        try:
            (stage/MODULES).rename(target/MODULES)
        except OSError:
            if browsers:
                (target/BROWSERS).rename(stage/BROWSERS)
            raise
    return True
