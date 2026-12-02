"""Offline terminal observer lifecycle regressions. No real systemd or exchange."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import okx_panic_cleanup as cleanup
import okx_observers as observers
import okx_execution_observer as worker
import rollout_preflight as rollout
from okx_version import ENGINE_VERSION, STATE_SCHEMA

SOURCE=Path(__file__).resolve().parents[1]


class TerminalLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)/'bots'
        self.root=self.base/'sample'
        self.state=self.root/'state'
        self.state.mkdir(parents=True)
        self.units=Path(self.tmp.name)/'systemd'
        self.units.mkdir()
        self.service='okx-grid-sample'
        self.trade=self.service+'.service'
        self.combined='observer-'+self.service+'-combined.service'
        self.cfg={'version':ENGINE_VERSION,'instrument':'O-USDT-SWAP'}
        self.write(self.root/'config.json',self.cfg)
        (self.root/'okx_bot.py').write_bytes((SOURCE/'okx_bot.py').read_bytes())
        self.terminal()
        self.add_unit('combined')
        self.calls=[]
        self.reload=False
        self.disabled=set()
        self.enterContext(patch.object(cleanup,'BOT_ROOT',self.base))
        self.enterContext(patch.object(cleanup,'unit_props',side_effect=self.unit_props))
        self.enterContext(patch.object(cleanup,'call_systemctl',side_effect=self.systemctl))

    def write(self,path,data):
        path.write_text(json.dumps(data),encoding='utf-8')

    def terminal(self,mode='PANIC',position='0'):
        phase={'PANIC':'PANIC_DONE','HARD':'RETIRED'}[mode]
        self.write(self.state/'control.json',{'mode':mode})
        self.write(self.state/'control_ack.json',{'mode':mode,'phase':phase,'remaining_position':position})
        self.write(self.state/'bot_state.json',dict(self.cfg,schema_version=STATE_SCHEMA,
                   terminal_mode=phase,terminal_snapshot={'mode':phase,'position_contracts':position}))

    def add_unit(self,kind):
        unit='observer-'+self.service+'-'+kind+'.service'
        (self.units/unit).write_text(observers.unit_text(self.root,self.service,kind,SOURCE))
        return unit

    def guard(self,unit=None):
        return self.units/((unit or self.combined)+'.d')/cleanup.GUARD_NAME

    def unit_props(self,unit,*keys):
        if unit==self.trade:
            data={'LoadState':'loaded','WorkingDirectory':str(self.root),
                  'ActiveState':'deactivating','MainPID':'0'}
        else:
            self.assertTrue(unit.startswith('observer-'+self.service+'-'))
            data=dict.fromkeys(keys,'')
            data.update(LoadState='loaded',FragmentPath=str(self.units/unit),
                        PartOf=self.trade,KillMode='control-group',
                        WantedBy='' if unit in self.disabled else self.trade,
                        DropInPaths=str(self.guard(unit)) if self.reload and self.guard(unit).is_file() else '',
                        UnitFileState='disabled' if unit in self.disabled else 'enabled',
                        NeedDaemonReload='no')
        return {k:data[k] for k in keys}

    def systemctl(self,*args):
        self.calls.append(args)
        # Model acceptance, not completion of the async stop transaction.
        if args[:2]==('disable','--no-reload'):
            self.disabled.update(args[2:])
        elif args==('daemon-reload',):
            self.reload=True
        elif args[:2]==('stop','--no-block'):
            self.assertNotIn(self.trade,args)
            self.assertTrue(set(args[2:])<=self.disabled)
        else:
            self.fail('Unexpected systemd mutation: '+repr(args))

    def invoke(self):
        return cleanup.cleanup(self.root,self.service,self.units)

    def snapshot_state(self):
        return {p.name:p.read_bytes() for p in self.state.iterdir()}

    def test_panic_combined_durable_guard_and_nonblocking_stop(self):
        before=self.snapshot_state()
        self.assertTrue(self.invoke())
        self.assertEqual(self.guard().read_text(),cleanup.guard_text('PANIC_DONE'))
        self.assertEqual(self.calls,[('disable','--no-reload',self.trade,self.combined),
                                    ('daemon-reload',),('stop','--no-block',self.combined)])
        self.assertEqual(before,self.snapshot_state())

    def test_repeat_cleanup_is_idempotent_and_keeps_existing_guard_inode(self):
        self.assertTrue(self.invoke())
        inode=self.guard().stat().st_ino
        self.assertTrue(self.invoke())
        self.assertEqual(self.guard().stat().st_ino,inode)

    def test_hard_retired_with_residual_position(self):
        self.terminal('HARD','3.250')
        self.assertEqual(cleanup.confirmed_terminal(self.root),'RETIRED')
        self.assertFalse(cleanup.confirmed_panic(self.root))
        before=self.snapshot_state()
        self.assertTrue(self.invoke())
        self.assertIn('RETIRED',self.guard().read_text())
        self.assertEqual(before,self.snapshot_state())

    def test_retired_invalid_position_proofs(self):
        for a,b in [('1','2'),('-1','-1'),('NaN','NaN'),('Infinity','Infinity'),(True,True),(None,None)]:
            with self.subTest(a=a,b=b):
                self.terminal('HARD',a)
                st=json.loads((self.state/'bot_state.json').read_text())
                st['terminal_snapshot']['position_contracts']=b
                self.write(self.state/'bot_state.json',st)
                self.assertIsNone(cleanup.confirmed_terminal(self.root))
                self.assertFalse(self.invoke())
        self.assertFalse(self.calls)
        self.assertFalse(self.guard().exists())

    def test_panic_nonzero_and_unconfirmed_fail_closed(self):
        self.terminal('PANIC','1')
        self.assertFalse(self.invoke())
        self.terminal()
        self.write(self.state/'control_ack.json',{'mode':'PANIC','phase':'WAIT_PANIC_ORDER','remaining_position':'0'})
        self.assertFalse(self.invoke())
        self.assertFalse(self.calls)

    def test_run_pause_soft_and_crash_do_not_touch_units(self):
        # Even a stale terminal snapshot cannot authorize a nonterminal control.
        for mode in ('RUN','PAUSE','SOFT'):
            self.write(self.state/'control.json',{'mode':mode})
            self.assertFalse(self.invoke())
        (self.state/'control.json').unlink()
        self.assertFalse(self.invoke())
        self.assertFalse(self.calls)
        self.assertFalse(self.guard().exists())

    def test_hard_and_panic_in_progress_do_not_disable_observers(self):
        for mode in ('HARD','PANIC'):
            self.terminal(mode)
            self.write(self.state/'control_ack.json',{'mode':mode,'phase':'CANCEL_TPS','remaining_position':'0'})
            self.assertFalse(self.invoke())
        self.assertFalse(self.calls)

    def test_engine_pin_and_json_symlinks_fail_closed(self):
        (self.root/'okx_bot.py').write_bytes(b'wrong engine')
        self.assertFalse(self.invoke())
        (self.root/'okx_bot.py').write_bytes((SOURCE/'okx_bot.py').read_bytes())
        ack=self.state/'control_ack.json'
        moved=ack.with_name('other.json')
        ack.rename(moved)
        ack.symlink_to(moved)
        self.assertFalse(self.invoke())
        self.assertFalse(self.calls)

    def test_trading_unit_must_be_exiting(self):
        with patch.object(cleanup,'service_root_matches',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'exit state'):
                self.invoke()
        self.assertFalse(self.calls)

    def test_legacy_exact_pair_and_combined_all_cleaned_without_neighbor(self):
        legacy=[self.add_unit(k) for k in ('burst','execution')]
        neighbor='observer-okx-grid-sample-other-combined.service'
        (self.units/neighbor).write_text('neighbor')
        self.assertTrue(self.invoke())
        expected=set(legacy+[self.combined])
        self.assertEqual(set(self.calls[-1][2:]),expected)
        self.assertEqual((self.units/neighbor).read_text(),'neighbor')
        self.assertTrue(all(self.guard(u).is_file() for u in expected))

    def test_unknown_unit_template_never_stopped(self):
        (self.units/self.combined).write_text('custom')
        self.assertFalse(self.invoke())
        self.assertEqual(self.calls,[('disable','--no-reload',self.trade)])
        self.assertFalse(self.guard().exists())

    def test_unknown_dropin_never_overwritten(self):
        self.guard().parent.mkdir()
        extra=self.guard().parent/'override.conf'
        extra.write_text('custom')
        self.assertFalse(self.invoke())
        self.assertEqual(extra.read_text(),'custom')
        self.assertEqual(self.calls,[('disable','--no-reload',self.trade)])

    def test_guard_write_failure_still_queues_stop_without_false_success(self):
        with patch.object(cleanup,'install_guard',side_effect=OSError('disk full')):
            self.assertFalse(self.invoke())
        self.assertEqual(self.calls[-1],('stop','--no-block',self.combined))

    def test_guard_reload_failure_still_queues_stop_without_false_success(self):
        def broken(*args):
            if args==('daemon-reload',):
                raise RuntimeError('reload failed')
            return self.systemctl(*args)
        with patch.object(cleanup,'call_systemctl',side_effect=broken):
            self.assertFalse(self.invoke())
        self.assertEqual(self.calls[-1],('stop','--no-block',self.combined))
        self.assertTrue(self.guard().is_file())

    def test_stop_queue_failure_not_reported_as_success(self):
        def broken(*args):
            if args[:2]==('stop','--no-block'):
                raise RuntimeError('queue failed')
            return self.systemctl(*args)
        with patch.object(cleanup,'call_systemctl',side_effect=broken):
            self.assertFalse(self.invoke())
        self.assertTrue(self.guard().is_file())

    def test_observer_terminal_start_has_no_files_or_journal(self):
        for mode in ('PANIC','HARD'):
            self.terminal(mode)
            with patch.object(worker,'Observer',side_effect=AssertionError('observer created')), \
                 patch.object(worker.subprocess,'Popen',side_effect=AssertionError('journal created')):
                worker.run(self.root,self.service,'combined')
            self.assertFalse((self.root/'diagnostics').exists())

    def test_active_observer_start_reaches_unmodified_constructor(self):
        self.write(self.state/'control.json',{'mode':'RUN'})
        with patch.object(worker,'Observer',side_effect=RuntimeError('constructor reached')) as ctor:
            with self.assertRaisesRegex(RuntimeError,'constructor reached'):
                worker.run(self.root,self.service,'combined')
        ctor.assert_called_once_with(self.root,self.service,'burst')

    def test_manager_cannot_enable_terminal_observer_but_off_allowed(self):
        with patch.object(observers,'supports_versionless',return_value=True):
            with self.assertRaisesRegex(RuntimeError,'terminal'):
                observers.monitor_action(self.root,self.service,'combined','on',SOURCE,self.units,
                     base=self.base,run=lambda args:self.fail('systemd called'),active_fn=lambda _:False)
            calls=[]
            observers.monitor_action(self.root,self.service,'combined','off',SOURCE,self.units,
                     base=self.base,run=calls.append,active_fn=lambda _:False,
                     props_fn=lambda _: {'LoadState':'loaded'})
            self.assertEqual(calls,[['systemctl','disable','--now',self.combined]])

    def test_manager_cannot_provision_terminal_instance(self):
        (self.units/self.trade).write_text('test trading unit')
        (self.units/self.combined).unlink()
        with patch.object(observers.os,'geteuid',return_value=0):
            with self.assertRaisesRegex(RuntimeError,'terminal'):
                observers.provision_observers(
                    self.root,self.service,SOURCE,self.units,base=self.base,
                    run=lambda args:self.fail('systemd called'),active_fn=lambda _:False)
        self.assertFalse((self.units/self.combined).exists())
        self.assertFalse((self.root/'diagnostics').exists())

    def test_manager_active_enable_keeps_existing_contract(self):
        self.write(self.state/'control.json',{'mode':'RUN'})
        calls=[]
        observers.monitor_action(self.root,self.service,'burst','on',SOURCE,self.units,
                 base=self.base,run=calls.append,active_fn=lambda u:u==self.trade,
                 props_fn=lambda _: {'LoadState':'loaded'})
        self.assertEqual(calls,[['systemctl','enable','--now',self.combined]])


class SystemdPropertyContract(unittest.TestCase):
    """Exercise the real parser, not the unit_props mock used in lifecycle tests."""
    keys=('LoadState','FragmentPath','PartOf','WantedBy','RequiredBy','BoundBy',
          'ConsistsOf','RequisiteOf','UpheldBy','PropagatesStopTo','DropInPaths',
          'KillMode','ExecStop','ExecStopPost')

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.units=Path(tmp.name)/'units'
        self.units.mkdir()
        self.root=Path(tmp.name)/'sample'
        self.service='okx-grid-sample'
        self.unit='observer-'+self.service+'-combined.service'
        self.path=self.units/self.unit
        self.path.write_text(observers.unit_text(self.root,self.service,'combined',SOURCE))
        # Exact property shape observed on VPS systemd 259.5-0ubuntu3.4.
        self.data={k:'' for k in self.keys if k not in ('ExecStop','ExecStopPost')}
        self.data.update(LoadState='loaded',FragmentPath=str(self.path),
                         PartOf=self.service+'.service',WantedBy=self.service+'.service',
                         KillMode='control-group')

    def raw(self):
        return ''.join(f'{k}={v}\n' for k,v in self.data.items())

    def owned(self):
        with patch.object(cleanup,'call_systemctl',return_value=self.raw()) as call:
            result=cleanup.owned_observers(self.root,self.service,self.units,'PANIC_DONE')
            call.assert_called_once_with('show',self.unit,*[x for k in self.keys for x in ('-p',k)])
            return result

    def test_systemd259_omitted_empty_stop_commands(self):
        self.assertEqual(self.owned(),[self.unit])

    def test_explicit_empty_stop_commands(self):
        self.data.update(ExecStop='',ExecStopPost='')
        self.assertEqual(self.owned(),[self.unit])

    def test_each_nonempty_stop_command_rejected(self):
        for key in ('ExecStop','ExecStopPost'):
            with self.subTest(key=key):
                self.data[key]='{ path=/bin/false ; argv[]=/bin/false ; }'
                with self.assertRaisesRegex(RuntimeError,'Unexpected effective observer unit'):
                    self.owned()
                del self.data[key]

    def test_each_other_missing_property_rejected(self):
        for key in tuple(self.data):
            with self.subTest(key=key):
                value=self.data.pop(key)
                with self.assertRaisesRegex(RuntimeError,'missing='+key):
                    self.owned()
                self.data[key]=value

    def test_nonempty_dependency_still_rejected(self):
        self.data['RequiredBy']='other.service'
        with self.assertRaisesRegex(RuntimeError,'Unexpected effective observer unit'):
            self.owned()

    def test_unexpected_effective_dropin_still_rejected(self):
        self.data['DropInPaths']='/etc/systemd/system/service.d/custom.conf'
        with self.assertRaisesRegex(RuntimeError,'Unexpected effective observer unit'):
            self.owned()


class MaintenanceRelease(unittest.TestCase):
    def test_bot_upgrade_rejected_before_mutation(self):
        import okx_live_upgrade as upgrade
        import okx_manager_version as manager
        argv=['upgrader','bot','--bot','sample','--stage',str(SOURCE),
              '--package','unused.zip','--sha256','0'*64,
              '--from-engine',ENGINE_VERSION,'--confirm-live-stop']
        with patch.object(upgrade.sys,'argv',argv), \
             patch.object(upgrade.os,'geteuid',return_value=0), \
             patch.object(manager,'RELEASE_KIND','maintenance'), \
             patch.object(upgrade,'upgrade_bot') as mutate, \
             patch.object(upgrade,'stage_check') as attest:
            with self.assertRaisesRegex(RuntimeError,'Maintenance release forbids'):
                upgrade.main()
            mutate.assert_not_called()
            attest.assert_not_called()


class RolloutObserver(unittest.TestCase):
    def run_check(self,combined,active=True):
        calls=[]
        def props(unit):
            calls.append(unit)
            return {'LoadState':'loaded','ActiveState':'active' if active else 'inactive',
                    'MainPID':'1','FragmentPath':'/etc/systemd/system/'+unit}
        # Mock only the actual path check; never touch the real system manager.
        with patch.object(rollout.Path,'exists',return_value=combined), \
             patch.object(rollout.Path,'is_symlink',return_value=False), \
             patch.object(rollout,'unit_props',side_effect=props):
            if active:
                rollout.observer_preflight('sample')
            else:
                with self.assertRaises(rollout.Unsafe):
                    rollout.observer_preflight('sample')
        return calls

    def test_combined_preferred(self):
        self.assertEqual(self.run_check(True),['observer-okx-grid-sample-combined.service'])

    def test_broken_combined_does_not_fallback(self):
        self.assertEqual(self.run_check(True,False),['observer-okx-grid-sample-combined.service'])

    def test_legacy_requires_exact_pair(self):
        self.assertEqual(self.run_check(False),['observer-okx-grid-sample-execution.service',
                                              'observer-okx-grid-sample-burst.service'])


if __name__=='__main__':
    unittest.main()
