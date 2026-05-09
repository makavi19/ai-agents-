# /agents/safety_execution/risk_management.py

from dataclasses import dataclass
from typing import Dict, Optional
from enum import Enum

from core.session_manager import session_mgr
from core.mt5_bridge import MT5Bridge, get_bridge


class RiskStatus(Enum):
    APPROVED = "approved"
    REDUCED_SIZE = "reduced_size"
    REJECTED = "rejected"
    DAILY_LIMIT = "daily_limit_reached"


@dataclass
class RiskCalculation:
    valid: bool
    status: RiskStatus
    lots: float
    risk_usd: float
    target_usd: float
    stop_pips: float
    value_per_pip: float
    margin_required: float
    daily_utilization: float
    reasoning: list


class RiskManager:
    """
    Position sizing and daily risk boundary enforcement
    Hard limits: $50 daily profit target, $15 daily loss limit
    """
    
    DAILY_PROFIT_TARGET = 50.0
    DAILY_LOSS_LIMIT = -15.0
    
    SESSION_RISK = {
        'pre_london': 10.0,
        'london': 15.0,
        'ny_overlap': 12.0,
        'ny_solo': 8.0,
    }
    
    MIN_RR = 2.0
    
    def __init__(self, bridge: Optional[MT5Bridge] = None):
        self.bridge = bridge or get_bridge()
    
    def calculate(
        self,
        setup: Dict,
        session_params: Dict,
        daily_pnl: float,
        current_open_risk: float = 0.0
    ) -> RiskCalculation:
        """Complete risk calculation for a proposed trade"""
        reasoning = []
        
        # Check daily boundaries
        if daily_pnl >= self.DAILY_PROFIT_TARGET:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.DAILY_LIMIT,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=0, value_per_pip=0, margin_required=0,
                daily_utilization=100.0,
                reasoning=["Daily profit target reached"]
            )
        
        if daily_pnl <= self.DAILY_LOSS_LIMIT:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.DAILY_LIMIT,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=0, value_per_pip=0, margin_required=0,
                daily_utilization=100.0,
                reasoning=["Daily loss limit hit"]
            )
        
        # Determine risk available
        session = session_mgr.get_current_session()
        max_session_risk = self.SESSION_RISK.get(session, 10.0)
        
        if daily_pnl > 0:
            available_daily = max(5.0, 15.0 - daily_pnl * 0.3)
        else:
            available_daily = abs(self.DAILY_LOSS_LIMIT - daily_pnl)
        
        max_risk = min(max_session_risk, available_daily)
        
        # Extract setup parameters
        symbol = setup.get('symbol', 'EURUSD')
        direction = setup.get('direction', 'buy')
        entry = setup.get('entry_price', 0)
        stop = setup.get('invalidation_price', 0)
        
        if entry <= 0 or stop <= 0 or entry == stop:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.REJECTED,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=0, value_per_pip=0, margin_required=0,
                daily_utilization=0,
                reasoning=["Invalid entry or stop price"]
            )
        
        # Calculate stop distance
        stop_pips = self._price_to_pips(symbol, abs(entry - stop))
        
        if stop_pips < 3:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.REJECTED,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=stop_pips, value_per_pip=0, margin_required=0,
                daily_utilization=0,
                reasoning=[f"Stop too tight: {stop_pips:.1f} pips"]
            )
        
        # Get lot size
        try:
            sizing = self.bridge.calculate_position_size(
                symbol=symbol,
                risk_amount=max_risk,
                stop_pips=stop_pips
            )
        except Exception as e:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.REJECTED,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=stop_pips, value_per_pip=0, margin_required=0,
                daily_utilization=0,
                reasoning=[f"Position sizing failed: {str(e)}"]
            )
        
        lots = sizing['lots']
        actual_risk = sizing['risk_usd']
        
        # Calculate targets
        tp1 = setup.get('take_profit_1', entry + stop_pips * self._pip_value(symbol) * 1)
        tp2 = setup.get('take_profit_2', entry + stop_pips * self._pip_value(symbol) * 2)
        
        reward_pips = self._price_to_pips(symbol, abs(tp2 - entry))
        rr = reward_pips / stop_pips if stop_pips > 0 else 0
        
        if rr < self.MIN_RR:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.REJECTED,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=stop_pips, value_per_pip=sizing.get('value_per_pip', 0),
                margin_required=sizing.get('margin_required', 0),
                daily_utilization=0,
                reasoning=[f"R:R {rr:.2f} below minimum {self.MIN_RR}"]
            )
        
        target_usd = actual_risk * rr
        
        # Cap to daily target
        if daily_pnl + target_usd > self.DAILY_PROFIT_TARGET + 10:
            target_usd = max(self.DAILY_PROFIT_TARGET - daily_pnl + 5, actual_risk * 1.5)
            reasoning.append(f"Target capped to ${target_usd:.2f}")
        
        daily_util = (abs(daily_pnl) + actual_risk) / 15.0 * 100
        
        # Margin check
        account = self.bridge.get_account_info()
        if sizing.get('margin_required', 0) > account['free_margin'] * 0.5:
            return RiskCalculation(
                valid=False,
                status=RiskStatus.REJECTED,
                lots=0, risk_usd=0, target_usd=0,
                stop_pips=stop_pips, value_per_pip=sizing['value_per_pip'],
                margin_required=sizing['margin_required'],
                daily_utilization=daily_util,
                reasoning=["Insufficient free margin"]
            )
        
        reasoning.extend([
            f"Session: {session}, max risk: ${max_risk:.2f}",
            f"Stop: {stop_pips:.1f} pips, R:R = 1:{rr:.1f}",
            f"Position: {lots:.2f} lots, Risk: ${actual_risk:.2f}",
            f"Target: ${target_usd:.2f}",
            f"Daily utilization: {daily_util:.1f}%"
        ])
        
        return RiskCalculation(
            valid=True,
            status=RiskStatus.APPROVED,
            lots=lots,
            risk_usd=actual_risk,
            target_usd=target_usd,
            stop_pips=stop_pips,
            value_per_pip=sizing['value_per_pip'],
            margin_required=sizing['margin_required'],
            daily_utilization=daily_util,
            reasoning=reasoning
        )
    
    def _price_to_pips(self, symbol: str, price_diff: float) -> float:
        """Convert price difference to pips"""
        if 'JPY' in symbol:
            return price_diff / 0.01
        elif 'XAU' in symbol:
            return price_diff / 0.1
        elif 'XAG' in symbol:
            return price_diff / 0.01
        return price_diff / 0.0001
    
    def _pip_value(self, symbol: str) -> float:
        """Single pip in price terms"""
        if 'JPY' in symbol:
            return 0.01
        elif 'XAU' in symbol:
            return 0.1
        elif 'XAG' in symbol:
            return 0.01
        return 0.0001
    
    def calculate_partial_close(
        self,
        position,
        current_price: float,
        target_achieved: float
    ) -> Dict:
        """Recommend partial close: 50% at 1R, move SL to breakeven"""
        if target_achieved >= 100:
            return {'action': 'close_full', 'percent': 100, 'reason': 'Target reached'}
        
        if target_achieved >= 50:
            return {
                'action': 'partial_close',
                'percent': 50,
                'move_sl_to': position.open_price,
                'reason': 'Secure 1R, runner to 2R+'
            }
        
        if position.profit > 0 and target_achieved >= 25:
            return {
                'action': 'move_stop',
                'move_sl_to': position.open_price,
                'reason': 'Protect entry'
            }
        
        return {'action': 'hold', 'reason': 'Insufficient profit'}
