# /agents/market_intelligence/market_scanner.py

import asyncio
from typing import Dict, List, Optional
import pandas as pd

from core.session_manager import session_mgr
from core.mt5_bridge import get_bridge


class MarketScanner:
    """
    Scans all 9 pairs for ICT setups asynchronously
    """
    
    def __init__(self):
        self.bridge = get_bridge()
        self.active_setups: List[dict] = []
        
    async def scan_all_pairs(self, market_data: Dict[str, pd.DataFrame] = None) -> List[dict]:
        """
        Scan active pairs for setups
        """
        active_pairs = session_mgr.get_active_pairs()
        
        if market_data is None:
            # Fetch data for all pairs
            market_data = await self._fetch_all_data(active_pairs)
        
        dxy_bias = market_data.get('dxy_bias', {})
        
        setups = []
        for pair in active_pairs:
            if pair not in market_data:
                continue
            
            setup = self._analyze_pair(pair, market_data[pair], dxy_bias)
            if setup.get('valid'):
                setups.append(setup)
        
        # Sort by quality
        setups.sort(key=lambda x: x['quality_score'], reverse=True)
        return setups[:3]
    
    async def _fetch_all_data(self, pairs: List[str]) -> Dict:
        """Fetch M15 data for all pairs"""
        data = {'dxy_bias': {}}  # Will be populated separately
        
        for pair in pairs:
            try:
                df = self.bridge.get_historical_data(pair, 'M15', 100)
                data[pair] = {
                    'm15': df,
                    'h1': self._resample_to_h1(df)
                }
            except Exception as e:
                print(f"Failed to fetch {pair}: {e}")
        
        return data
    
    def _resample_to_h1(self, m15_df: pd.DataFrame) -> pd.DataFrame:
        """Convert M15 to H1"""
        return m15_df.resample('1H').agg({
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last',
            'tick_volume': 'sum'
        }).dropna()
    
    def _analyze_pair(self, symbol: str, data: Dict, dxy_bias: Dict) -> Dict:
        """Quick scan for setup potential"""
        df_m15 = data['m15']
        
        # Check DXY alignment
        expected_dir = dxy_bias.get('pair_directions', {}).get(symbol)
        if not expected_dir:
            return {'valid': False}
        
        # Look for basic structure (simplified - full validation in StrategySpecialist)
        recent = df_m15.tail(20)
        
        # Check for potential OB zone
        highs = recent['high'].values
        lows = recent['low'].values
        
        # Simple: price near recent extreme with DXY alignment
        current = df_m15['close'].iloc[-1]
        
        setup = {
            'symbol': symbol,
            'valid': True,
            'direction': expected_dir,
            'current_price': current,
            'm15_data': df_m15,
            'h1_data': data.get('h1'),
            'quality_score': 5,  # Base, will be refined
            'timestamp': pd.Timestamp.now()
        }
        
        return setup