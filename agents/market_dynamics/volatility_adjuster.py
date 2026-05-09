# /agents/market_dynamics/volatility_adjuster.py

import pandas as pd
import numpy as np
from dataclasses import dataclass
from typing import Dict, Literal, List

from core.session_manager import session_mgr
from core.mt5_bridge import MT5Bridge, get_bridge


@dataclass
class VolatilityAssessment:
    tradeable: bool
    quality_score: int
    recommended_size_multiplier: float
    atr_current: float
    atr_percentile: float
    spread_status: Literal['normal', 'elevated', 'prohibitive']
    reasoning: List[str]


class VolatilityAdjuster:
    """
    Pre-trade volatility filter
    """
    
    THRESHOLDS = {
        'pre_london': {
            'min_atr_percentile': 30,
            'max_atr_percentile': 80,
            'max_spread_pips': 2.0,
        },
        'london': {
            'min_atr_percentile': 20,
            'max_atr_percentile': 95,
            'max_spread_pips': 3.0,
        },
        'ny_overlap': {
            'min_atr_percentile': 25,
            'max_atr_percentile': 90,
            'max_spread_pips': 4.0,
        },
        'ny_solo': {
            'min_atr_percentile': 15,
            'max_atr_percentile': 75,
            'max_spread_pips': 2.5,
        }
    }
    
    def __init__(self, bridge: MT5Bridge = None):
        self.bridge = bridge or get_bridge()
        self.historical_atr = {}
        
    def analyze(self, pair_data: Dict[str, pd.DataFrame] = None) -> VolatilityAssessment:
        """Main entry: assess market conditions"""
        session = session_mgr.get_current_session()
        reasoning = []
        
        # Use EURUSD as main proxy
        if pair_data is None:
            try:
                df = self.bridge.get_historical_data('EURUSD', 'M15', 100)
                pair_data = {'EURUSD': df}
            except:
                return VolatilityAssessment(
                    tradeable=False, quality_score=0, recommended_size_multiplier=0,
                    atr_current=0, atr_percentile=50, spread_status='prohibitive',
                    reasoning=["No data available"]
                )
        
        df = pair_data.get('EURUSD')
        if df is None:
            df = list(pair_data.values())[0]
        
        # Calculate ATR
        atr_current = self._calc_atr(df, 14)
        atr_historical = df['close'].diff().abs().rolling(14).mean().tail(20)
        atr_percentile = self._percentile(atr_current, atr_historical.dropna())
        
        # Mock spread check (would use real spread in production)
        spread_pips = 1.5
        spread_status = self._classify_spread(session, spread_pips)
        
        thresholds = self.THRESHOLDS.get(session, self.THRESHOLDS['london'])
        
        # Decision
        tradeable = True
        checks = {
            'atr_range': thresholds['min_atr_percentile'] <= atr_percentile <= thresholds['max_atr_percentile'],
            'spread_ok': spread_status != 'prohibitive',
        }
        
        for check, passed in checks.items():
            if not passed:
                tradeable = False
                reasoning.append(f"{check}: FAILED")
        
        if tradeable:
            reasoning.append("All volatility checks passed")
        
        # Size multiplier
        if 30 <= atr_percentile <= 70:
            atr_score = 100
        elif atr_percentile < 30:
            atr_score = 50 + atr_percentile
        else:
            atr_score = 100 - (atr_percentile - 70) * 2
        
        quality = int(atr_score * 0.6 + (40 if spread_status == 'normal' else 20))
        
        session_mult = {
            'pre_london': 0.7, 'london': 1.0,
            'ny_overlap': 0.9, 'ny_solo': 0.6
        }.get(session, 1.0)
        
        multiplier = min(1.5, (quality / 100) * 1.5 * session_mult)
        
        reasoning.append(f"Quality: {quality}, Multiplier: {multiplier:.2f}")
        
        return VolatilityAssessment(
            tradeable=tradeable and quality >= 60,
            quality_score=quality,
            recommended_size_multiplier=round(multiplier, 2),
            atr_current=atr_current,
            atr_percentile=atr_percentile,
            spread_status=spread_status,
            reasoning=reasoning
        )
    
    def _calc_atr(self, df: pd.DataFrame, period: int) -> float:
        """Wilder's ATR"""
        high_low = df['high'] - df['low']
        high_close = abs(df['high'] - df['close'].shift())
        low_close = abs(df['low'] - df['close'].shift())
        true_range = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr = true_range.ewm(span=period, adjust=False).mean()
        return atr.iloc[-1]
    
    def _percentile(self, current: float, historical: pd.Series) -> float:
        """Calculate percentile rank"""
        if len(historical) == 0:
            return 50
        count = sum(historical < current)
        return (count / len(historical)) * 100
    
    def _classify_spread(self, session: str, spread_pips: float) -> str:
        """Categorize spread level"""
        from core.config import config
        
        thresholds = self.THRESHOLDS.get(session, {})
        max_normal = thresholds.get('max_spread_pips', 3.0)
        
        if spread_pips <= max_normal:
            return 'normal'
        elif spread_pips <= max_normal * 2:
            return 'elevated'
        return 'prohibitive'
