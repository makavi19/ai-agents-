# /agents/strategy_logic/strategy_specialist.py

import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Literal, Tuple
from dataclasses import dataclass
from enum import Enum

from core.session_manager import session_mgr


class SetupGrade(Enum):
    INVALID = 0
    WEAK = 1
    ACCEPTABLE = 2
    STRONG = 3
    PERFECT = 4


@dataclass
class ValidationResult:
    passed: bool
    grade: SetupGrade
    score: int  # 0-10
    entry_price: Optional[float]
    invalidation_price: Optional[float]
    take_profit_1: Optional[float]
    take_profit_2: Optional[float]
    take_profit_3: Optional[float]
    reasoning: List[str]
    concerns: List[str]


class StrategySpecialist:
    """
    ICT setup validator: Order Blocks, Fair Value Gaps, Market Structure
    """
    
    # Minimum requirements by session
    MIN_GRADE = {
        'pre_london': SetupGrade.STRONG,    # Only A+ setups
        'london': SetupGrade.ACCEPTABLE,     # Standard quality
        'ny_overlap': SetupGrade.ACCEPTABLE, # But news-aware
        'ny_solo': SetupGrade.STRONG,        # High conviction only
    }
    
    # ICT concepts configuration
    OB_LOOKBACK = 20      # Bars to look back for Order Blocks
    FVG_MIN_SIZE = 0.0001  # Minimum gap size (1 pip for forex)
    STRUCTURE_CONFIRMATION_BARS = 3  # Bars to confirm structure shift
    
    def __init__(self):
        self.grade_weights = {
            'ob_quality': 0.25,
            'fvg_quality': 0.20,
            'htf_alignment': 0.25,
            'dxy_confluence': 0.15,
            'risk_reward': 0.15,
        }
    
    def validate_setup(
        self,
        setup: Dict,
        dxy_bias: Dict,
        smt_boost: int = 0,
        session: str = 'london'
    ) -> ValidationResult:
        """
        Full validation pipeline for a single setup
        """
        reasoning = []
        concerns = []
        
        # 1. Check basic data integrity
        if not self._validate_data_availability(setup):
            return ValidationResult(
                passed=False,
                grade=SetupGrade.INVALID,
                score=0,
                entry_price=None,
                invalidation_price=None,
                take_profit_1=None,
                take_profit_2=None,
                take_profit_3=None,
                reasoning=["Insufficient price data"],
                concerns=["Setup rejected"]
            )
        
        df_m15 = setup['m15_data']
        df_h1 = setup.get('h1_data', df_m15)  # Fallback if no H1
        
        direction = setup.get('direction', 'buy').lower()
        
        # 2. Find Order Block
        ob_result = self._find_order_block(df_m15, direction)
        if not ob_result['found']:
            return self._reject("No valid Order Block found", concerns)
        
        reasoning.append(f"OB found: {ob_result['type']} at {ob_result['zone']}")
        
        # 3. Find Fair Value Gap
        fvg_result = self._find_fvg(df_m15, direction)
        fvg_valid = fvg_result['found']
        
        # 4. Check HTF alignment (H1 trend)
        htf_aligned = self._check_h1_alignment(df_h1, direction)
        
        # 5. Calculate grade components
        scores = {
            'ob_quality': self._score_ob(ob_result),
            'fvg_quality': self._score_fvg(fvg_result) if fvg_valid else 3,
            'htf_alignment': 4 if htf_aligned else 1,
            'dxy_confluence': self._score_dxy_alignment(setup, dxy_bias),
            'risk_reward': 0,  # Calculated below
        }
        
        # 6. Calculate optimal entry and targets
        entry_zone = self._calculate_optimal_entry(
            ob_result, fvg_result if fvg_valid else None, direction
        )
        
        stop_loss = self._calculate_stop_loss(
            ob_result, entry_zone, direction, concerns
        )
        
        # Minimum R:R check
        current_price = df_m15['close'].iloc[-1]
        risk_pips = abs(entry_zone['ideal'] - stop_loss)
        
        # Typical target: next HTF liquidity pool or 2:1 minimum
        tp1, tp2, tp3 = self._calculate_targets(
            entry_zone['ideal'], stop_loss, direction, df_h1
        )
        
        reward_risk = abs(tp2 - entry_zone['ideal']) / risk_pips if risk_pips > 0 else 0
        scores['risk_reward'] = min(4, int(reward_risk))
        
        # 7. Calculate final score
        raw_score = sum(
            scores[k] * self.grade_weights[k] * 10 / 4  # Normalize to ~10
            for k in scores
        )
        
        # Apply bonuses/penalties
        final_score = raw_score + (smt_boost * 0.2)  # SMT bonus
        
        # Session constraint check
        min_grade = self.MIN_GRADE.get(session, SetupGrade.ACCEPTABLE)
        grade = self._score_to_grade(final_score)
        
        passed = grade.value >= min_grade.value and reward_risk >= 2.0
        
        if not passed:
            if grade.value < min_grade.value:
                concerns.append(f"Grade {grade.name} below session minimum {min_grade.name}")
            if reward_risk < 2.0:
                concerns.append(f"R:R {reward_risk:.1f} below 2.0 minimum")
        
        # Build result
        for k, v in scores.items():
            reasoning.append(f"{k}: {v}/4")
        reasoning.append(f"SMT boost: +{smt_boost * 0.2:.1f}")
        reasoning.append(f"Final score: {final_score:.1f}/10")
        reasoning.append(f"R:R = 1:{reward_risk:.1f}")
        
        return ValidationResult(
            passed=passed,
            grade=grade,
            score=int(final_score),
            entry_price=entry_zone['ideal'],
            invalidation_price=stop_loss,
            take_profit_1=tp1,
            take_profit_2=tp2,
            take_profit_3=tp3,
            reasoning=reasoning,
            concerns=concerns
        )
    
    # ============ ICT DETECTION METHODS ============
    
    def _find_order_block(self, df: pd.DataFrame, direction: str) -> Dict:
        """
        Detect ICT Order Block: last opposing candle before MSS
        """
        if len(df) < self.OB_LOOKBACK + 5:
            return {'found': False}
        
        # Look for Market Structure Shift (MSS)
        recent_highs = df['high'].rolling(5, center=True).max()
        recent_lows = df['low'].rolling(5, center=True).min()
        
        # Find potential MSS points
        for i in range(-self.OB_LOOKBACK, -3):
            idx = len(df) + i  # Negative indexing from end
            
            # Bullish MSS: close above previous swing high
            if direction == 'BUY':
                if df['close'].iloc[idx] > recent_highs.iloc[idx-3]:
                    # Look back for last bearish candle before this
                    for j in range(idx-1, max(idx-10, 0), -1):
                        if df['close'].iloc[j] < df['open'].iloc[j]:  # Bearish
                            ob_candle = df.iloc[j]
                            return {
                                'found': True,
                                'type': 'bullish_ob',
                                'index': j,
                                'candle': ob_candle,
                                'zone': (ob_candle['low'], ob_candle['high']),
                                'mitigation_low': ob_candle['low'],
                                'fresh': df['low'].iloc[idx:].min() > ob_candle['low'],
                                'mitigated_count': sum(
                                    df['low'].iloc[idx:] <= ob_candle['low']
                                )
                            }
            
            # Bearish MSS: close below previous swing low
            else:  # SELL
                if df['close'].iloc[idx] < recent_lows.iloc[idx-3]:
                    for j in range(idx-1, max(idx-10, 0), -1):
                        if df['close'].iloc[j] > df['open'].iloc[j]:  # Bullish
                            ob_candle = df.iloc[j]
                            return {
                                'found': True,
                                'type': 'bearish_ob',
                                'index': j,
                                'candle': ob_candle,
                                'zone': (ob_candle['low'], ob_candle['high']),
                                'mitigation_high': ob_candle['high'],
                                'fresh': df['high'].iloc[idx:].max() < ob_candle['high'],
                                'mitigated_count': sum(
                                    df['high'].iloc[idx:] >= ob_candle['high']
                                )
                            }
        
        return {'found': False}
    
    def _find_fvg(self, df: pd.DataFrame, direction: str) -> Dict:
        """
        Detect Fair Value Gap: 3-candle pattern with gap between wicks
        """
        if len(df) < 10:
            return {'found': False}
        
        # Check last 5 candles for FVG
        for i in range(-6, -1):
            if i + 2 >= 0:  # Would exceed bounds
                continue
            
            c1 = df.iloc[i]      # First candle
            c2 = df.iloc[i+1]    # FVG candle (impulse)
            c3 = df.iloc[i+2]    # Confirming candle
            
            # Bullish FVG: c2 gaps up (low > c1 high) AND c3 doesn't fill
            if direction == 'BUY':
                gap_low = c1['high']
                gap_high = c2['low']
                
                if gap_high > gap_low + self.FVG_MIN_SIZE:  # Valid gap up
                    # Check if partially filled
                    fill_ratio = (c3['low'] - gap_low) / (gap_high - gap_low) if gap_high > gap_low else 1
                    
                    return {
                        'found': True,
                        'type': 'bullish_fvg',
                        'direction': 'up',
                        'gap': (gap_low, gap_high),
                        'filled': c3['low'] <= gap_high,  # Partial or full fill
                        'fill_ratio': max(0, min(1, fill_ratio)),
                        'distance_to_price': df['close'].iloc[-1] - gap_low,
                        'freshness': 1.0 - max(0, min(1, fill_ratio))  # 1 = fresh
                    }
            
            # Bearish FVG: c2 gaps down (high < c1 low)
            else:
                gap_high = c1['low']
                gap_low = c2['high']
                
                if gap_low < gap_high - self.FVG_MIN_SIZE:  # Valid gap down
                    fill_ratio = (gap_high - c3['high']) / (gap_high - gap_low) if gap_high > gap_low else 1
                    
                    return {
                        'found': True,
                        'type': 'bearish_fvg',
                        'direction': 'down',
                        'gap': (gap_low, gap_high),
                        'filled': c3['high'] >= gap_low,
                        'fill_ratio': max(0, min(1, fill_ratio)),
                        'distance_to_price': gap_high - df['close'].iloc[-1],
                        'freshness': 1.0 - max(0, min(1, fill_ratio))
                    }
        
        return {'found': False}
    
    def _check_h1_alignment(self, df: pd.DataFrame, direction: str) -> bool:
        """
        Verify H1 trend matches intended direction
        Uses 20 EMA slope and swing structure
        """
        if len(df) < 50:
            return True  # Assume aligned if insufficient data
        
        # Calculate EMAs
        ema20 = df['close'].ewm(span=20).mean()
        ema50 = df['close'].ewm(span=50).mean()
        
        # Trend direction
        ema_slope = ema20.iloc[-1] - ema20.iloc[-5]
        
        if direction == 'BUY':
            # Bullish alignment: price > EMA20 > EMA50, upward slope
            return (
                df['close'].iloc[-1] > ema20.iloc[-1] > ema50.iloc[-1] and
                ema_slope > 0
            )
        else:
            return (
                df['close'].iloc[-1] < ema20.iloc[-1] < ema50.iloc[-1] and
                ema_slope < 0
            )
    
    # ============ SCORING & CALCULATION ============
    
    def _score_ob(self, ob: Dict) -> int:
        """0-4 quality score for Order Block"""
        if not ob.get('found'):
            return 0
        
        score = 2  # Base for found
        
        # Freshness bonus
        if ob.get('fresh', False):
            score += 1
        
        # Low mitigation count
        if ob.get('mitigated_count', 0) == 0:
            score += 1
        
        # OB type preference (breaker blocks score lower)
        if 'breaker' in ob.get('type', ''):
            score -= 1
        
        return max(0, min(4, score))
    
    def _score_fvg(self, fvg: Dict) -> int:
        """0-4 quality score for FVG"""
        if not fvg.get('found'):
            return 0
        
        score = 2
        
        # Freshness
        score += int(fvg.get('freshness', 0) * 2)
        
        return max(0, min(4, score))
    
    def _score_dxy_alignment(self, setup: Dict, dxy_bias: Dict) -> int:
        """Score alignment with DXY bias"""
        pair_direction = setup.get('direction', '').lower()
        expected = dxy_bias.get('pair_directions', {}).get(setup.get('symbol', ''))
        
        if not expected or not pair_direction:
            return 2  # Neutral
        
        if pair_direction == expected:
            return 4  # Strong alignment
        return 1  # Contradiction
    
    def _calculate_optimal_entry(
        self,
        ob: Dict,
        fvg: Optional[Dict],
        direction: str
    ) -> Dict:
        """
        Calculate entry zone combining OB and FVG
        """
        ob_zone = ob.get('zone', (0, 0))
        
        # Default: middle of OB
        if direction == 'BUY':
            ideal = ob_zone[0] + (ob_zone[1] - ob_zone[0]) * 0.3  # Lower 30%
        else:
            ideal = ob_zone[0] + (ob_zone[1] - ob_zone[0]) * 0.7  # Upper 30%
        
        # Refine with FVG if available and overlapping
        if fvg and fvg.get('found'):
            fvg_zone = fvg.get('gap', ob_zone)
            
            # Check overlap
            overlap_low = max(ob_zone[0], fvg_zone[0])
            overlap_high = min(ob_zone[1], fvg_zone[1])
            
            if overlap_low < overlap_high:  # Valid overlap
                if direction == 'BUY':
                    ideal = overlap_low  # Bottom of confluence
                else:
                    ideal = overlap_high  # Top of confluence
        
        return {
            'min': min(ob_zone[0], ideal),
            'max': max(ob_zone[1], ideal),
            'ideal': ideal,
            'ob_zone': ob_zone,
            'fvg_zone': fvg.get('gap') if fvg else None
        }
    
    def _calculate_stop_loss(
        self,
        ob: Dict,
        entry_zone: Dict,
        direction: str,
        concerns: List[str]
    ) -> float:
        """
        Stop beyond OB mitigation point or structure point
        """
        ob_zone = ob.get('zone', (0, 0))
        buffer = 0.0005  # 5 pips buffer for forex
        
        symbol = ob.get('symbol', 'EURUSD')
        if 'JPY' in symbol:
            buffer = 0.05
        elif 'XAU' in symbol:
            buffer = 0.5
        
        if direction == 'BUY':
            # Stop below OB low
            sl = ob_zone[0] - buffer
            
            # Validate: stop not too far (>2% risk implies bad setup)
            risk_distance = entry_zone['ideal'] - sl
            if risk_distance > entry_zone['ideal'] * 0.015:  # >1.5%
                concerns.append("Wide stop - tight invalidation structure preferable")
            
            return sl
        else:
            sl = ob_zone[1] + buffer
            return sl
    
    def _calculate_targets(
        self,
        entry: float,
        stop: float,
        direction: str,
        df_h1: pd.DataFrame
    ) -> Tuple[float, float, float]:
        """
        Calculate 1R, 2R, 3R targets
        Also consider liquidity levels from H1 structure
        """
        risk = abs(entry - stop)
        
        # Base R multiples
        if direction == 'BUY':
            tp1 = entry + risk      # 1R
            tp2 = entry + risk * 2  # 2R
            tp3 = entry + risk * 3  # 3R
        else:
            tp1 = entry - risk
            tp2 = entry - risk * 2
            tp3 = entry - risk * 3
        
        # Refine with liquidity: look for recent swing points
        if len(df_h1) >= 20:
            recent_highs = df_h1['high'].tail(20).nlargest(3)
            recent_lows = df_h1['low'].tail(20).nsmallest(3)
            
            if direction == 'BUY':
                # Adjust TP2 to nearest resistance if within 0.5R
                for level in recent_highs:
                    if abs(level - tp2) < risk * 0.5:
                        tp2 = level - 0.0002  # Just before liquidity
                        break
            else:
                for level in recent_lows:
                    if abs(level - tp2) < risk * 0.5:
                        tp2 = level + 0.0002
                        break
        
        return round(tp1, 5), round(tp2, 5), round(tp3, 5)
    
    def _score_to_grade(self, score: float) -> SetupGrade:
        """Convert 0-10 score to grade enum"""
        if score >= 8.5:
            return SetupGrade.PERFECT
        elif score >= 7:
            return SetupGrade.STRONG
        elif score >= 5:
            return SetupGrade.ACCEPTABLE
        elif score >= 3:
            return SetupGrade.WEAK
        return SetupGrade.INVALID
    
    def _validate_data_availability(self, setup: Dict) -> bool:
        """Check required data exists"""
        return 'm15_data' in setup and len(setup['m15_data']) >= 50
    
    def _reject(self, reason: str, concerns: List[str]) -> ValidationResult:
        """Standard rejection response"""
        concerns.append(reason)
        return ValidationResult(
            passed=False,
            grade=SetupGrade.INVALID,
            score=0,
            entry_price=None,
            invalidation_price=None,
            take_profit_1=None,
            take_profit_2=None,
            take_profit_3=None,
            reasoning=[reason],
            concerns=concerns
        )