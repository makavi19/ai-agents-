import json
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
import pandas as pd
import numpy as np


class FeedbackLoop:
    """
    Trade journaling and performance tracking using Excel
    """

    COLUMNS = [
        'id', 'mode', 'timestamp_utc', 'session', 'ticket', 'symbol', 'direction',
        'entry_price', 'lots', 'stop_loss', 'take_profit', 'risk_usd',
        'target_r_usd', 'dxy_bias', 'setup_quality', 'profit_usd',
        'exit_price', 'exit_time', 'r_multiple', 'screenshot_path', 'notes'
    ]

    def __init__(self, db_path: str = "data/journal.xlsx"):
        self.db_path = db_path
        self._ensure_dirs()
        self._init_database()

    def _ensure_dirs(self):
        """Create data directory"""
        Path("data").mkdir(exist_ok=True)

    def _init_database(self):
        """Initialize Excel file with headers if missing"""
        if not Path(self.db_path).exists():
            df = pd.DataFrame(columns=self.COLUMNS)
            df.to_excel(self.db_path, index=False, engine='openpyxl')

    def log_entry(self, state: Dict) -> Dict:
        """Log new trade entry to Excel"""
        now = datetime.utcnow()

        setup = state.get('validated_setup', {})
        risk = state.get('risk_calculation', {})
        result = state.get('trade_result', {})

        # Read existing data
        if Path(self.db_path).exists():
            df = pd.read_excel(self.db_path, engine='openpyxl')
        else:
            df = pd.DataFrame(columns=self.COLUMNS)

        # Determine next ID
        next_id = int(df['id'].max()) + 1 if not df.empty and 'id' in df.columns and df['id'].notna().any() else 1

        mode = state.get('mode', 'live')
        
        record = {
            'id': next_id,
            'mode': mode,
            'timestamp_utc': now.isoformat(),
            'session': state.get('session', 'unknown'),
            'ticket': result.get('ticket'),
            'symbol': setup.get('symbol'),
            'direction': setup.get('direction'),
            'entry_price': result.get('price'),
            'lots': risk.get('lots'),
            'stop_loss': setup.get('stop_loss'),
            'take_profit': setup.get('take_profit_2'),
            'risk_usd': risk.get('risk_usd'),
            'target_r_usd': risk.get('target_usd'),
            'dxy_bias': state.get('dxy_bias', {}).get('dxy_direction'),
            'setup_quality': setup.get('score', 0),
            'profit_usd': np.nan,
            'exit_price': np.nan,
            'exit_time': np.nan,
            'r_multiple': np.nan,
            'screenshot_path': np.nan,
            'notes': json.dumps({
                'reasoning': setup.get('reasoning', []),
                'concerns': setup.get('concerns', [])
            })
        }

        # Append and save
        new_row = pd.DataFrame([record])
        df = pd.concat([df, new_row], ignore_index=True)
        df.to_excel(self.db_path, index=False, engine='openpyxl')

        return {'success': True, 'db_id': next_id}

    def log_exit(self, ticket: int, exit_data: Dict):
        """Update trade with exit info in Excel"""
        profit = exit_data.get('profit', 0)

        if not Path(self.db_path).exists():
            return

        df = pd.read_excel(self.db_path, engine='openpyxl')

        # Find the trade by ticket
        mask = df['ticket'] == ticket
        if not mask.any():
            return

        # Get original risk for R-multiple calculation
        risk_usd = df.loc[mask, 'risk_usd'].values[0]
        if pd.isna(risk_usd) or risk_usd == 0:
            risk_usd = 1

        r_multiple = profit / risk_usd

        # Update the row
        df.loc[mask, 'exit_price'] = exit_data.get('price')
        df.loc[mask, 'exit_time'] = datetime.utcnow().isoformat()
        df.loc[mask, 'profit_usd'] = profit
        df.loc[mask, 'r_multiple'] = round(r_multiple, 2)

        df.to_excel(self.db_path, index=False, engine='openpyxl')

    def get_open_trades(self) -> List[Dict]:
        """Get all open positions from Excel"""
        if not Path(self.db_path).exists():
            return []

        df = pd.read_excel(self.db_path, engine='openpyxl')

        # Open trades: exit_price is NaN/None/empty
        open_df = df[df['exit_price'].isna() | (df['exit_price'] == '')]

        # Convert NaN to None for JSON compatibility
        records = open_df.replace({np.nan: None}).to_dict('records')
        return records

    def get_daily_pnl(self, date: str = None) -> float:
        """Calculate today's realized P&L from Excel"""
        if date is None:
            date = datetime.utcnow().strftime('%Y-%m-%d')

        if not Path(self.db_path).exists():
            return 0.0

        df = pd.read_excel(self.db_path, engine='openpyxl')

        # Filter trades that exited today
        df['exit_date'] = pd.to_datetime(df['exit_time'], errors='coerce').dt.strftime('%Y-%m-%d')
        today_df = df[df['exit_date'] == date]

        pnl = today_df['profit_usd'].sum()
        return float(pnl) if pd.notna(pnl) else 0.0