from datetime import datetime
from typing import List, Dict, Literal
from pathlib import Path
import pandas as pd

from core.session_manager import session_mgr


class Sheriff:
    """
    Enforces:
    - Maximum 2 simultaneous trades
    - No correlated pair conflicts
    - Session-appropriate exposure
    """

    MAX_TRADES = 2

    CORRELATION_GROUPS = {
        'euro_block': ['EURUSD', 'GBPUSD', 'USDCHF'],
        'dollar_commodity': ['USDCAD', 'XAUUSD', 'XAGUSD'],
        'ozzie_kiwi': ['AUDUSD', 'NZDUSD'],
    }

    INVERSE_PAIRS = {
        ('EURUSD', 'USDCHF'),
        ('GBPUSD', 'USDCHF'),
        ('XAUUSD', 'EURUSD'),
    }

    COLUMNS = [
        'id', 'mode', 'timestamp_utc', 'session', 'ticket', 'symbol', 'direction',
        'entry_price', 'lots', 'stop_loss', 'take_profit', 'risk_usd',
        'target_r_usd', 'dxy_bias', 'setup_quality', 'profit_usd',
        'exit_price', 'exit_time', 'r_multiple', 'screenshot_path', 'notes'
    ]

    def __init__(self, db_path: str = "data/journal.xlsx"):
        self.db_path = db_path
        self._ensure_db()

    def _ensure_db(self):
        """Create data directory and Excel file with headers if missing"""
        Path("data").mkdir(exist_ok=True)

        if not Path(self.db_path).exists():
            df = pd.DataFrame(columns=self.COLUMNS)
            df.to_excel(self.db_path, index=False, engine='openpyxl')

    def review_trade(self, proposed_setup: dict, current_pnl: float) -> dict:
        """Final gatekeeper before execution"""
        symbol = proposed_setup['symbol']

        checks = {
            'trade_count': self._check_open_trades(),
            'correlation': self._check_correlation(symbol),
            'time_to_close': self._check_time_remaining(),
            'daily_pnl': self._check_daily_boundaries(current_pnl)
        }

        all_pass = all(c['passed'] for c in checks.values())

        return {
            'approved': all_pass,
            'checks': checks,
            'action_required': self._determine_action(checks),
            'modified_params': self._suggest_modifications(checks) if not all_pass else None
        }

    def _check_open_trades(self) -> dict:
        """Count current open positions from Excel"""
        if not Path(self.db_path).exists():
            return {
                'passed': True,
                'open_count': 0,
                'open_symbols': [],
                'can_add': self.MAX_TRADES
            }

        df = pd.read_excel(self.db_path, engine='openpyxl')

        # Open trades: exit_price is NaN/None/empty
        open_df = df[df['exit_price'].isna() | (df['exit_price'] == '')]
        open_trades = open_df.to_dict('records')
        open_symbols = [t['symbol'] for t in open_trades if pd.notna(t['symbol'])]

        return {
            'passed': len(open_trades) < self.MAX_TRADES,
            'open_count': len(open_trades),
            'open_symbols': open_symbols,
            'can_add': self.MAX_TRADES - len(open_trades)
        }

    def _check_correlation(self, new_symbol: str) -> dict:
        """Ensure new symbol doesn't correlate with open positions"""
        open_info = self._check_open_trades()
        open_symbols = open_info['open_symbols']

        conflicts = []

        for group_name, members in self.CORRELATION_GROUPS.items():
            group_overlap = set(open_symbols + [new_symbol]) & set(members)
            if len(group_overlap) > 1:
                conflicts.append({
                    'group': group_name,
                    'symbols': list(group_overlap)
                })

        for sym in open_symbols:
            pair = tuple(sorted([sym, new_symbol]))
            if pair in self.INVERSE_PAIRS:
                conflicts.append({
                    'type': 'inverse_correlation',
                    'pair': pair
                })

        return {
            'passed': len(conflicts) == 0,
            'conflicts': conflicts,
            'recommendation': 'close_conflicting' if conflicts else 'proceed'
        }

    def _check_time_remaining(self) -> dict:
        """Don't enter new trades near session end"""
        minutes_left = session_mgr.time_to_close()
        critical = 30

        return {
            'passed': minutes_left > critical,
            'minutes_to_close': minutes_left,
            'urgency': 'wind_down' if minutes_left < 60 else 'normal'
        }

    def _check_daily_boundaries(self, current_pnl: float) -> dict:
        """Hard stops for daily P&L"""
        DAILY_TARGET = 50
        DAILY_LIMIT = -15

        return {
            'passed': DAILY_LIMIT < current_pnl < DAILY_TARGET,
            'current_pnl': current_pnl,
            'distance_to_target': DAILY_TARGET - current_pnl if current_pnl < DAILY_TARGET else 0,
            'distance_to_limit': abs(DAILY_LIMIT - current_pnl) if current_pnl > DAILY_LIMIT else 0
        }

    def _determine_action(self, checks: dict) -> Literal['execute', 'modify', 'reject', 'close_existing']:
        if not checks['daily_pnl']['passed']:
            return 'reject'
        if not checks['time_to_close']['passed']:
            return 'reject'
        if not checks['trade_count']['passed']:
            return 'close_existing' if checks['correlation']['passed'] else 'reject'
        if not checks['correlation']['passed']:
            return 'modify'
        return 'execute'

    def _suggest_modifications(self, checks: dict) -> dict:
        """Suggest parameter changes"""
        mods = {}

        if not checks['correlation']['passed']:
            mods['close_first'] = checks['correlation']['conflicts']

        return mods