#!/usr/bin/env python3
"""One observer pair per active bot; never starts trading services."""
from __future__ import annotations
from okx_version import ENGINE_VERSION, STATE_SCHEMA
from okx_engine_integrity import attested_engine
import json
import os
from pathlib import Path
import re
import subprocess
import sys

KINDS=('burst','execution')
UNIT_KINDS=KINDS+('combined',)
PROVISION_KINDS=('combined',)
SERVICE_RE=re.compile(r'okx-grid-[a-z0-9-]+\Z')


def unit_name(service,kind):
    if not SERVICE_RE.fullmatch(service) or kind not in UNIT_KINDS:
        raise ValueError('Invalid OKX bot service / observer kind')
    return f'observer-{service}-{kind}.service'


def validate_root(root,service,base=Path('/root/okx')):
    root=Path(root)
    base=Path(base).resolve(strict=True)
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError('Observer root missing or unsafe')
    resolved=root.resolve(strict=True)
    if resolved != base/service.removeprefix('okx-grid-'):
        raise RuntimeError('Observer root/service identity mismatch')
    cfg_file=root/'config.json'
    if not cfg_file.is_file() or cfg_file.is_symlink():
        raise RuntimeError('Observer config missing or unsafe')
    cfg=json.loads(cfg_file.read_text(encoding='utf-8'))
    if not isinstance(cfg,dict) or not isinstance(cfg.get('version'),str):
        raise RuntimeError('Invalid observer config')
    return resolved,cfg


def supports_versionless(root, service, base=Path('/root/okx')):
    resolved,cfg=validate_root(root,service,base)
    ver=cfg['version']
    # A running instance must match this engine's identity and state schema.
    # Version syntax or chronology alone does NOT establish ABI compatibility.
    state_file=resolved/'state/bot_state.json'
    try:
        if state_file.is_symlink():return False
        st=json.loads(state_file.read_text(encoding='utf-8'))
        if (not isinstance(st,dict) or st.get('schema_version')!=STATE_SCHEMA
                or st.get('version')!=ver or st.get('instrument')!=cfg.get('instrument')):
            return False
    except (OSError,ValueError):
        return False
    engine=resolved/'okx_bot.py'
    return engine.is_file() and not engine.is_symlink() and attested_engine(resolved,cfg,st)


def supports_unstarted_current(root,service,source,base=Path('/root/okx')):
    """Only a never-started CURRENT engine may provision observers without state.

    Normal existing instances must continue passing supports_versionless().
    Never create dummy trading state just to satisfy observer provisioning.
    """
    import hashlib
    try:
        resolved,cfg=validate_root(root,service,base)
        state=resolved/'state'
        if (cfg.get('version')!=ENGINE_VERSION or cfg.get('live_trading') is not False
                or not state.is_dir() or state.is_symlink()
                or any(state.iterdir())):
            return False
        if not re.fullmatch(r'[A-Z0-9]{1,32}-USDT-SWAP',str(cfg.get('instrument',''))):
            return False
        installed=resolved/'okx_bot.py'
        expected=Path(source)/'okx_bot.py'
        if (not installed.is_file() or installed.is_symlink()
                or not expected.is_file() or expected.is_symlink()):
            return False
        return (hashlib.sha256(installed.read_bytes()).digest()==hashlib.sha256(expected.read_bytes()).digest()
                and attested_engine(resolved,cfg))
    except (OSError,ValueError,TypeError):
        return False


def unit_text(root,service,kind,source):
    name=unit_name(service,kind)
    root=Path(root)
    source=Path(source)
    if any(ch.isspace() for ch in str(root)) or not str(root).isascii():
        raise RuntimeError('Unsafe root path in observer unit')
    if any(ch.isspace() for ch in str(source)) or not str(source).isascii():
        raise RuntimeError('Unsafe source path in observer unit')
    script=source/'okx_execution_observer.py'
    if not script.is_file() or script.is_symlink():
        raise RuntimeError('Observer module missing or unsafe')
    limits=('CPUQuota=10%\nMemoryMax=192M\n' if kind=='combined'
            else 'CPUQuota=5%\nMemoryMax=96M\n')
    return (f'[Unit]\nDescription=Read-only OKX {kind} observer ({service})\n'
            'After=network-online.target '+service+'.service\n'
            'PartOf='+service+'.service\n'
            'ConditionPathExists='+str(root/'config.json')+'\n\n'
            '[Service]\nType=simple\nUser=root\n'
            'Environment=PYTHONDONTWRITEBYTECODE=1\n'
            f'WorkingDirectory={source}\n'
            f'ExecStart=/usr/bin/python3 -B {script} --root {root} --service {service} --mode {kind}\n'
            'Restart=on-failure\nRestartSec=5\nUMask=0077\nNoNewPrivileges=true\n'
            'Nice=10\nIOSchedulingClass=idle\n'
            + limits +
            'ProtectSystem=strict\n'
            f'ReadWritePaths={root}/diagnostics\n'
            f'ReadOnlyPaths={root}\n'
            'ProtectHome=read-only\nIPAddressDeny=any\n\n'
            '[Install]\nWantedBy='+service+'.service\n')


def _run(args):
    subprocess.run(args,check=True,timeout=45,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)


def props(unit):
    result=subprocess.run(['systemctl','show',unit,'--no-pager',
        '-p','LoadState','-p','ActiveState','-p','UnitFileState'],
        capture_output=True,text=True,timeout=10,check=True)
    return dict(x.split('=',1) for x in result.stdout.splitlines() if '=' in x)


def _collision_guard(service,kind,systemd_dir,active_fn):
    expected=unit_name(service,kind)
    # Includes unknown externally installed observer units for this bot/kind.
    for item in Path(systemd_dir).glob('observer-'+service+'-'+kind+'*.service'):
        if item.name!=expected and active_fn(item.name):
            raise RuntimeError('Duplicate active observer: '+item.name)


def provision_observers(root,service,source,systemd_dir=Path('/etc/systemd/system'),
                        *,base=Path('/root/okx'),run=_run,active_fn=None):
    """Create+ENABLE observers for new bot, NEVER start its trading service.

    On incomplete work, try to remove our newly created units and enable links.
    Does not overwrite or manipulate existing or unknown observer units.
    """
    if os.geteuid()!=0:
        raise RuntimeError('Root required to provision observer systemd units')
    root,cfg=validate_root(root,service,base)
    if not (supports_versionless(root,service,base)
            or supports_unstarted_current(root,service,source,base)):
        raise RuntimeError('Observer provisioning requires current engine with matching state, or pristine unstarted current engine')
    systemd_dir=Path(systemd_dir)
    if not systemd_dir.is_dir() or systemd_dir.is_symlink():
        raise RuntimeError('Unsafe systemd directory')
    if not (systemd_dir/(service+'.service')).is_file():
        raise RuntimeError('Trading service unit must exist before observer provisioning')
    if active_fn is None:
        active_fn=lambda unit: subprocess.run(
            ['systemctl','is-active','--quiet',unit],capture_output=True,timeout=8).returncode==0
    if active_fn(service+'.service'):
        raise RuntimeError('Provisioning only permitted before new trading service starts')
    from okx_panic_cleanup import confirmed_terminal
    if confirmed_terminal(root) is not None:
        raise RuntimeError('Refuse observer provisioning for terminal instance')
    # Validate entire plan BEFORE changes.
    planned=[]
    for kind in PROVISION_KINDS:
        _collision_guard(service,kind,systemd_dir,active_fn)
        unit=unit_name(service,kind)
        f=systemd_dir/unit
        text=unit_text(root,service,kind,source)
        if f.exists() or f.is_symlink() or (systemd_dir/(unit+'.d')).exists():
            raise RuntimeError('Existing observer unit requires explicit migration: '+unit)
        planned.append((unit,f,text))
    created=[]; enabled=[]
    try:
        (root/'diagnostics').mkdir(mode=0o700,parents=True,exist_ok=True)
        for unit,f,content in planned:
            fd=os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o644)
            created.append((unit,f))
            with os.fdopen(fd,'w',encoding='utf-8') as out:
                out.write(content)
                out.flush();os.fsync(out.fileno())
        run(['systemctl','daemon-reload'])
        for unit,f in created:
            run(['systemctl','enable',unit])  # NOT '--now': NEVER start trading.
            enabled.append(unit)
        # Nothing started, these will start with trading unit because of WantedBy.
        return tuple(u for u,f in created)
    except BaseException:
        for unit,f in reversed(created):
            try:run(['systemctl','disable',unit])
            except Exception:pass
        for unit,f in created:
            try:f.unlink()
            except OSError:pass
        try:run(['systemctl','daemon-reload'])
        except Exception:pass
        raise


def monitor_action(root,service,kind,action,source,systemd_dir=Path('/etc/systemd/system'),
                   *,base=Path('/root/okx'),run=_run,active_fn=None,props_fn=props):
    root,cfg=validate_root(root,service,base)
    if not supports_versionless(root,service,base):
        raise RuntimeError('Not a versionless observer instance')
    control_kind=kind
    combined=Path(systemd_dir)/unit_name(service,'combined')
    if action in ('on','off') and kind in ('burst','execution') and combined.is_file():
        control_kind='combined'  # Both read-only modes share a process.
    unit=unit_name(service,control_kind)
    target=Path(systemd_dir)/unit
    if active_fn is None:
        active_fn=lambda n: subprocess.run(
            ['systemctl','is-active','--quiet',n],capture_output=True,timeout=8).returncode==0
    if action=='report':
        subprocess.run([sys.executable,'-B',str(Path(source)/'okx_execution_observer.py'),
                        '--root',str(root),'--mode',kind,'--report'],check=True,timeout=30)
        return
    if action not in ('on','off'):
        raise ValueError('Invalid observer command')
    if action=='on':
        from okx_panic_cleanup import confirmed_terminal
        if confirmed_terminal(root) is not None:
            raise RuntimeError('Refuse observer enable for terminal instance')
    _collision_guard(service,control_kind,systemd_dir,active_fn)
    if not target.is_file() or target.is_symlink():
        raise RuntimeError('Versionless observer unit not installed')
    expected=unit_text(root,service,control_kind,source)
    if control_kind=='combined':
        print('OBSERVER_MODES_COUPLED=burst+execution',flush=True)
    if target.read_text(encoding='utf-8')!=expected:
        raise RuntimeError('Observer unit differs from expected template; refusing modification')
    p=props_fn(unit)
    if p.get('LoadState')!='loaded':
        raise RuntimeError('Observer systemd unit is not loaded')
    if action=='off':
        run(['systemctl','disable','--now',unit])
        return
    # Only enable prepared monitor; never attempt to start trading service.
    trade_active=active_fn(service+'.service')
    if trade_active:
        run(['systemctl','enable','--now',unit])
    else:
        run(['systemctl','enable',unit])
