# /agents/strategy_logic/smt_sentinel.py

import pandas as pd
import numpy as np
from typing import Optional, Dict


class SMTSentinel:
    """
    Smart Money Tool: Gold vs Silver divergence detection
    """
    
    def __init__(self):
        self.primary = 'XAUUSD'
        self.secondary = 'XAGUSD'
        self.correlation_threshold = 0.75
        
    def analyze(self, gold_df: pd.DataFrame, silver_df: pd.DataFrame, 
                dxy_bias: Dict) -> Optional[Dict]:
        """
        Detect SMT divergence between XAUUSD and XAGUSD
        """
        if len(gold_df) < 20 or len(silver_df) < 20:
            return None
        
        # Check correlation
        correlation = gold_df['close'].corr(silver_df['close'])
        
        if correlation < self.correlation_threshold:
            return {
                'valid': False,
                'reason': f'Correlation too low: {correlation:.2f}'
            }
        
        # Find swing points
        gold_swings = self._find_swings(gold_df)
        silver_swings = self._find_swings(silver_df)
        
        # Detect divergence
        smt_type = self._classify_divergence(gold_swings, silver_swings)
        
        if not smt_type:
            return {'valid': False, 'reason': 'No divergence detected'}
        
        expected_direction = 'buy' if smt_type == 'bullish' else 'sell'
        dxy_expected = dxy_bias.get('pair_directions', {}).get('XAUUSD')
        
        return {
            'valid': True,
            'smt_type': smt_type,
            'strength': 75,
            'expected_direction': expected_direction,
            'dxy_aligned': expected_direction == dxy_expected,
            'quality_boost': 2 if expected_direction == dxy_expected else 0,
            'entry_timing': 'immediate' if expected_direction == dxy_expected else 'wait'
        }
    
    def _find_swings(self, df: pd.DataFrame, lookback: int = 10) -> Dict:
        """Find recent swing highs and lows"""
        highs = df['high'].values
        lows = df['low'].values
        
        return {
            'last_high': highs[-lookback:].max(),
            'last_low': lows[-lookback:].min(),
            'prev_high': highs[-lookback*2:-lookback].max(),
            'prev_low': lows[-lookback*2:-lookback].min()
        }
    
    def _classify_divergence(self, gold: Dict, silver: Dict) -> Optional[str]:
        """
        Bullish SMT: Gold higher low, Silver lower low (Gold leading)
        Bearish SMT: Gold lower high, Silver higher high (Gold showing weakness)
        """
        # Bullish
        gold_hl = gold['last_low'] > gold['prev_low']
        silver_ll = silver['last_low'] < silver['prev_low']
        
        if gold_hl and silver_ll:
            return 'bullish'
        
        # Bearish
        gold_lh = gold['last_high'] < gold['prev_high']
        silver_hh = silver['last_high'] > silver['prev_high']
        
        if gold_lh and silver_hh:
            return 'bearish'
        
        return None