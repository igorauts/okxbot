"""Single-character symbols through actual consumers; no exchange/systemd IO."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from decimal import Decimal as D
import okx_contracts as contracts
import okx_setup as setup
import okxbot as manager
import okx_observers as observers
from okx_version import ENGINE_VERSION
from tests import test_first_start_full_audit as first
from tests import test_r6_maintenance as finance

ROOT=Path(__file__).resolve().parents[1]

def spec(coin,rule='normal'):
    return dict(first.SPEC,instId=coin+'-USDT-SWAP',ctValCcy=coin,ruleType=rule)

class Ticker(unittest.TestCase):
    def test_real_catalog_exact_match_and_fresh_spec(self):
        rows=[spec('O'),spec('OP'),spec('S'),spec('W','pre_market'),spec('X','unknown'),dict(spec('Y'),state='suspend'),dict(spec('Z'),ctType='inverse')]
        with patch.object(setup,'okx_req',return_value=rows):
            cat=setup.available_usdt_swaps()
        self.assertEqual(list(cat),['O','OP','S','W'])
        for text in ('o','O-USDT','o-usdt-swap','OUSDT'):
            self.assertEqual(setup.find_ticker_matches(cat,text),['O','OP'])
        with patch.object(setup,'ticker_text_input',return_value='O'),patch.object(setup,'menu',side_effect=AssertionError('exact match should win')):
            self.assertEqual(setup.choose_ticker(None,cat),'O')
        with patch.object(setup,'okx_req',return_value=[spec('O')]):
            self.assertTrue(manager.verify_fresh_contract(dict(coin='O',instrument='O-USDT-SWAP',spec=spec('O'))))
        with patch.object(setup,'okx_req',return_value=[spec('O','pre_market')]):
            with self.assertRaises(RuntimeError):manager.verify_fresh_contract(dict(coin='O',instrument='O-USDT-SWAP',spec=spec('O')))

    def test_bounds_and_contract_safety_unchanged(self):
        for coin in ('O','S','W','1','BTC','A'*32):
            self.assertEqual(contracts.validate_spec(coin+'-USDT-SWAP',spec(coin)),coin)
        for coin in ('','A'*33,'o','О','A_B','O-'):
            with self.subTest(coin=coin),self.assertRaises(ValueError):contracts.base_coin(coin+'-USDT-SWAP')
        for field,bad in [('instId','S-USDT-SWAP'),('instType','SPOT'),('ctType','inverse'),('settleCcy','USD'),('state','suspend'),('ctValCcy','S'),('tickSz','0'),('ctVal','NaN'),('lotSz','-1'),('minSz','Infinity')]:
            with self.subTest(field=field),self.assertRaises(ValueError):contracts.validate_spec('O-USDT-SWAP',dict(spec('O'),**{field:bad}))

    def test_premarket_not_selected_without_ack(self):
        cat={'O':spec('O','pre_market'),'OP':spec('OP'),'ON':spec('ON')}
        class Screen:
            def getmaxyx(self):return (40,100)
        with patch.object(setup,'ticker_text_input',side_effect=['O',None]),patch.object(setup,'menu',side_effect=[2,0,1,3]):
            self.assertIsNone(setup.choose_ticker(Screen(),cat))
        with patch.object(setup,'ticker_text_input',return_value='O'),patch.object(setup,'menu',side_effect=[2,0,0]):
            self.assertEqual(setup.choose_ticker(Screen(),cat),'O')

    def test_observer_real_engine_attestation(self):
        with tempfile.TemporaryDirectory() as td:
            base=Path(td);root=base/'ofresh';root.mkdir();(root/'state').mkdir()
            (root/'okx_bot.py').write_bytes((ROOT/'okx_bot.py').read_bytes())
            cfg=dict(version=ENGINE_VERSION,instrument='O-USDT-SWAP',live_trading=False)
            path=root/'config.json';path.write_text(json.dumps(cfg))
            check=lambda:observers.supports_unstarted_current(root,'okx-grid-ofresh',ROOT,base)
            self.assertTrue(check())
            for inst in ('-USDT-SWAP','O-USD-SWAP','О-USDT-SWAP','A'*33+'-USDT-SWAP'):
                path.write_text(json.dumps(dict(cfg,instrument=inst)));self.assertFalse(check())

    def test_legacy_report_identity_and_incomplete(self):
        def head(c):return '[00:00:00] 📊 OKX '+c+' GRID STATISTICS'
        done=manager._STATS_DONE
        text='\n'.join([head('O'),'correct',done,head('OP'),'foreign',done,head('O'),'incomplete'])
        self.assertEqual(manager.journal_last_complete_report(text,'O-USDT-SWAP'),'\n'.join([head('O'),'correct',done]))
        self.assertIsNone(manager.journal_last_complete_report('\n'.join([head('O'),'unfinished',head('S'),'foreign',done]),'O-USDT-SWAP'))

    def test_three_financial_consumers_real_paths(self):
        fixture=finance.UnifiedFinance();self.addCleanup(fixture.doCleanups);fixture.setUp()
        inst='O-USDT-SWAP';fixture.inst=inst;fixture.cfg['instrument']=inst
        fixture.stats['instrument']=inst;fixture.stats['financial_anchor']['instrument']=inst
        (fixture.root/'config.json').write_text(json.dumps(fixture.cfg));fixture.write()
        (fixture.root/'state/bot_state.json').write_text(json.dumps(dict(instrument=inst,cycles={})))
        self.assertIn('ИТОГОВЫЙ PnL: +$15.17068988',fixture.manager())
        full,totals=fixture.full();self.assertIn('Открытая позиция: 621 O',full)
        compact=fixture.compact();self.assertEqual(compact['position'],'621 O');self.assertEqual(compact['net'],totals[0]);self.assertEqual(totals,[D('15.17068988')])

    def test_real_first_start_boundary(self):
        fixture=first.FirstStart();self.addCleanup(fixture.doCleanups)
        row=spec('O');inst=row['instId']
        with patch.object(first,'SPEC',row),patch.object(first,'INST',inst):
            fixture.setUp();fixture.ctx.update(name='ofresh',coin='O',instrument=inst,spec=row)
            root=fixture.create('yes')
            self.assertEqual(fixture.boot,[root.name]);self.assertEqual(len(fixture.audits),1)
            self.assertEqual(json.loads((root/'state/bot_state.json').read_text())['instrument'],inst)
            self.assertEqual(len(fixture.enable),1)
            self.assertIn('Открытая позиция:         0.00000000 O',fixture.audits[0])

    def test_contract_card_actual_validator_and_fee_scope(self):
        row=dict(spec('O'),instFamily='O-USDT')
        with patch.object(setup,'okx_req',side_effect=[[row],[{'bidPx':'1','low24h':'0.9','high24h':'1.1'}],[{'maker':'-0.0002','taker':'-0.0005'}]]) as req:
            card=setup.load_contract('O',{})
        self.assertEqual(card['instrument'],'O-USDT-SWAP');self.assertEqual(card['inst_family'],'O-USDT')
        self.assertEqual(req.call_args_list[2].kwargs['params'],{'instType':'SWAP','instFamily':'O-USDT'})

    def test_unchanged_reader_registration_and_funding_accept_o(self):
        from okx_position_reader_core import Registration, validate_registrations, build_snapshot, RegistryError
        from okx_funding_ledger import instrument, LedgerError
        inst='O-USDT-SWAP';reg=Registration('ofresh',inst)
        self.assertEqual(validate_registrations([reg]),(reg,))
        with self.assertRaises(RegistryError):validate_registrations([reg,Registration('other',inst)])
        snap=build_snapshot(response={'code':'0','data':[{'instId':inst,'posSide':'net','pos':'1'}]},instruments=(inst,),started_ns=1,completed_ns=2)
        self.assertEqual(snap.slice(inst,not_before_ns=1)['rows'][0]['pos'],'1')
        self.assertEqual(instrument(inst),inst)
        with self.assertRaises(LedgerError):instrument('-USDT-SWAP')
