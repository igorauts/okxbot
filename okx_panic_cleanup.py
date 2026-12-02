#!/usr/bin/env python3
"""Local-only terminal lifecycle cleanup. No exchange API or trading state writes.

ExecStopPost must never wait synchronously for an observer ordered After the
exiting trading unit. A successful cleanup schedules the stop, not its
completion. The observer also refuses a confirmed terminal start independently.
"""
import argparse
import json
import os
import re
import subprocess
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from okx_paths import state_file
from okx_version import STATE_SCHEMA
from okx_engine_integrity import attested_engine

BOT_ROOT = Path('/root/okx')
UNIT_DIR = Path('/etc/systemd/system')
SOURCE = Path(__file__).resolve().parent
SERVICE_RE = re.compile(r'^okx-grid-[a-z0-9-]+$')
GUARD_NAME = '99-terminal-disabled.conf'


def load_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'Unsafe or missing JSON: {path.name}')
    raw=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(raw,dict):
        raise ValueError(f'Expected JSON object: {path.name}')
    return raw


def confirmed_terminal(root):
    """Return a proven terminal phase, or None. Never infer from inactivity."""
    root=Path(root)
    try:
        if root.is_symlink() or (root/'state').is_symlink():
            return None
        control=load_json(root/'state'/'control.json')
        mode=control.get('mode')
        phase={'PANIC':'PANIC_DONE','HARD':'RETIRED'}.get(mode)
        if phase is None:
            return None
        cfg=load_json(root/'config.json')
        st=load_json(state_file(root))
        ack=load_json(root/'state'/'control_ack.json')
        snap=st.get('terminal_snapshot')
        if not (isinstance(cfg.get('version'),str)
                and cfg['version']==st.get('version')
                and type(st.get('schema_version')) is int
                and st['schema_version']==STATE_SCHEMA
                and isinstance(cfg.get('instrument'),str)
                and cfg['instrument']
                and cfg['instrument']==st.get('instrument')
                and st.get('terminal_mode')==phase
                and ack.get('mode')==mode and ack.get('phase')==phase
                and isinstance(snap,dict) and snap.get('mode')==phase
                and attested_engine(root,cfg,st)):
            return None
        # Preserve the original PANIC zero contract; HARD deliberately leaves
        # an unprotected position, so require matching finite nonnegative values.
        a=ack.get('remaining_position')
        b=snap.get('position_contracts')
        if phase=='PANIC_DONE':
            if str(a)!='0' or str(b)!='0':
                return None
        else:
            if type(a) not in (str,int,float) or type(b) not in (str,int,float):
                return None
            a,b=Decimal(str(a)),Decimal(str(b))
            if not (a.is_finite() and b.is_finite() and a>=0 and a==b):
                return None
        # Do not authorize cleanup from a control request changed during reads.
        if load_json(root/'state'/'control.json')!=control:
            return None
        return phase
    except (OSError,ValueError,TypeError,KeyError,InvalidOperation):
        return None


def confirmed_panic(root):
    """Compatibility predicate used by existing offline contracts."""
    return confirmed_terminal(root)=='PANIC_DONE'


def call_systemctl(*args):
    result=subprocess.run(['systemctl','--no-pager',*args],
                          capture_output=True,text=True,timeout=8)
    if result.returncode:
        raise RuntimeError(f'systemctl {" ".join(args)}: {result.stderr[:350]}')
    return result.stdout


def unit_props(unit,*keys):
    raw=call_systemctl('show',unit,*[x for k in keys for x in ('-p',k)])
    p=dict(x.split('=',1) for x in raw.splitlines() if '=' in x)
    # systemd 259 omits empty ExecStop/ExecStopPost command arrays even
    # with --all. The exact unit template and allowed effective drop-ins
    # are checked by owned_observers; nonempty commands still fail there.
    # Never default missing identity, dependency or lifecycle properties.
    for key in ('ExecStop','ExecStopPost'):
        if key in keys:
            p.setdefault(key,'')
    missing=[k for k in keys if k not in p]
    if missing:
        raise RuntimeError('Incomplete systemd properties: '+unit+' missing='+','.join(missing))
    return p


def service_root_matches(root,service):
    p=unit_props(service+'.service','LoadState','WorkingDirectory','ActiveState','MainPID')
    return (p['LoadState']=='loaded' and p['WorkingDirectory']==str(root)
            and p['ActiveState'] in ('deactivating','inactive','failed')
            and p['MainPID']=='0')


def guard_text(phase):
    return (f'# Confirmed terminal {phase} observer.\n'
            '# Explicit operator maintenance required to remove.\n'
            '[Unit]\nConditionPathExists=!/dev/null\n')


def check_guard(unit_dir,unit,phase):
    directory=unit_dir/(unit+'.d')
    guard=directory/GUARD_NAME
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise RuntimeError('Unsafe terminal guard directory: '+unit)
    if directory.exists() and any(p!=guard for p in directory.iterdir()):
        raise RuntimeError('Unknown observer drop-in: '+unit)
    if guard.is_symlink() or (guard.exists() and
            (not guard.is_file() or guard.read_text(encoding='utf-8')!=guard_text(phase))):
        raise RuntimeError('Unexpected terminal guard: '+unit)
    return guard


def owned_observers(root,service,unit_dir,phase):
    # Exact managed unit names and template; never expand a systemctl wildcard.
    # Reject custom effective dependencies that could propagate a stop.
    from okx_observers import UNIT_KINDS,unit_text
    units=[]
    for kind in UNIT_KINDS:
        unit=f'observer-{service}-{kind}.service'
        path=unit_dir/unit
        if not path.exists() and not path.is_symlink():
            continue
        if (path.is_symlink() or not path.is_file() or
                path.read_text(encoding='utf-8')!=unit_text(root,service,kind,SOURCE)):
            raise RuntimeError('Observer identity/template mismatch: '+unit)
        guard=check_guard(unit_dir,unit,phase)
        p=unit_props(unit,'LoadState','FragmentPath','PartOf','WantedBy',
                     'RequiredBy','BoundBy','ConsistsOf','RequisiteOf','UpheldBy',
                     'PropagatesStopTo','DropInPaths','KillMode','ExecStop','ExecStopPost')
        if not (p['LoadState']=='loaded' and p['FragmentPath']==str(path)
                and p['PartOf']==service+'.service'
                and set(p['WantedBy'].split())<={service+'.service'}
                and set(p['DropInPaths'].split())<={str(guard)}
                and p['KillMode']=='control-group'
                and all(not p[k] for k in ('RequiredBy','BoundBy','ConsistsOf',
                         'RequisiteOf','UpheldBy','PropagatesStopTo','ExecStop','ExecStopPost'))):
            raise RuntimeError('Unexpected effective observer unit: '+unit)
        units.append(unit)
    return units


def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
    try:os.fsync(fd)
    finally:os.close(fd)


def install_guard(unit_dir,unit,phase):
    guard=check_guard(unit_dir,unit,phase)
    if guard.exists():
        return guard
    guard.parent.mkdir(mode=0o755,exist_ok=True)
    # Publish complete bytes atomically, never overwrite an unknown guard.
    fd,name=tempfile.mkstemp(prefix='.terminal-',dir=guard.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as out:
            out.write(guard_text(phase))
            os.fchmod(out.fileno(),0o644)
            out.flush()
            os.fsync(out.fileno())
        os.link(tmp,guard)
    finally:
        tmp.unlink(missing_ok=True)
    fsync_dir(guard.parent)
    fsync_dir(unit_dir)
    return guard


def cleanup(root,service,unit_dir=UNIT_DIR):
    root=Path(root)
    unit_dir=Path(unit_dir)
    if (not SERVICE_RE.fullmatch(service) or root.resolve()!=root
            or root.parent!=BOT_ROOT or service!='okx-grid-'+root.name
            or unit_dir.is_symlink() or not unit_dir.is_dir()):
        raise ValueError('Refuse cleanup: service/root/unit directory identity mismatch')
    # The common crash/restart path must remain read-only and fast.
    phase=confirmed_terminal(root)
    if phase is None:
        print('TERMINAL CLEANUP SKIP: no confirmed terminal state',flush=True)
        return False
    if not service_root_matches(root,service):
        raise RuntimeError('Refuse cleanup: trading unit identity or exit state mismatch')
    failures=[]
    targets=[]
    try:
        targets=owned_observers(root,service,unit_dir,phase)
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        failures.append(str(exc))
    # Preserve the established terminal bot autostart disable even on observer
    # housekeeping failure. Never issue stop/start/restart for the trading unit.
    if confirmed_terminal(root)!=phase:
        raise RuntimeError('Terminal proof changed before cleanup')
    for unit in targets:
        try:
            install_guard(unit_dir,unit,phase)
        except (OSError,ValueError,RuntimeError) as exc:
            failures.append(f'{unit}: guard install: {exc}')
    try:
        call_systemctl('disable','--no-reload',service+'.service',*targets)
        print('TERMINAL CLEANUP AUTOSTART DISABLED:',service,flush=True)
    except (RuntimeError,subprocess.TimeoutExpired) as exc:
        failures.append(str(exc))
    if targets:
        try:
            call_systemctl('daemon-reload')
            for unit in targets:
                guard=unit_dir/(unit+'.d')/GUARD_NAME
                p=unit_props(unit,'DropInPaths','UnitFileState','NeedDaemonReload')
                if (not guard.is_file() or guard.is_symlink()
                        or guard.read_text(encoding='utf-8')!=guard_text(phase)
                        or str(guard) not in p['DropInPaths'].split()
                        or p['UnitFileState']!='disabled' or p['NeedDaemonReload']!='no'):
                    failures.append('Terminal guard/disable not verified: '+unit)
        except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
            failures.append(str(exc))
        # Stop even if guard persistence/reload failed; startup has an
        # independent read-only terminal proof check. Never wait for stop jobs.
        try:
            call_systemctl('stop','--no-block',*targets)
            print('TERMINAL CLEANUP STOP QUEUED:',service,'observers=',len(targets),flush=True)
        except (RuntimeError,subprocess.TimeoutExpired) as exc:
            failures.append(str(exc))
    elif not failures:
        print('TERMINAL CLEANUP NO_MANAGED_OBSERVERS:',service,flush=True)
    if failures:
        for err in failures:print('TERMINAL CLEANUP WARNING:',err,flush=True)
        return False
    print('TERMINAL CLEANUP REQUEST_ACCEPTED:',service,phase,
          'observers=',len(targets),'stop_completion=not_waited',flush=True)
    return True


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--service',required=True)
    args=parser.parse_args()
    if os.geteuid()!=0:
        print('TERMINAL CLEANUP WARNING: expected systemd root execution',flush=True)
        return
    try:
        cleanup(args.root,args.service)
    except Exception as exc:
        # Housekeeping failure must not convert a clean terminal exit to a
        # systemd Restart=on-failure event.
        print('TERMINAL CLEANUP WARNING:',type(exc).__name__,str(exc)[:300],flush=True)

if __name__=='__main__':
    main()
