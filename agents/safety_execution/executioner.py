# /agents/safety_execution/executioner.py

import time
import logging
from typing import Dict, Optional, Literal
from dataclasses import dataclass
from enum import Enum

from core.mt5_bridge import MT5Bridge, get_bridge, OrderResult

logger = logging.getLogger('Executioner')


class ExecutionStatus(Enum):
    SUCCESS = "success"
    PARTIAL_FILL = "partial_fill"
    FAILED = "failed"
    RETRYING = "retrying"
    REJECTED = "rejected"


@dataclass
class ExecutionReport:
    status: ExecutionStatus
    order_result: Optional[OrderResult]
    attempts: int
    final_price: Optional[float]
    slippage_accepted: bool
    alternative_action: Optional[str]


class Executioner:
    """
    Order execution with retry logic
    """
    
    MAX_RETRIES = 3
    RETRY_DELAY_MS = 250
    
    def __init__(self, bridge: Optional[MT5Bridge] = None):
        self.bridge = bridge or get_bridge()
    
    def send_order(
        self,
        symbol: str,
        direction: Literal['BUY', 'SELL'],
        volume: float,
        sl: float,
        tp: float,
        deviation: int = 10
    ) -> ExecutionReport:
        """Execute order with retry"""
        
        last_result = None
        
        for attempt in range(1, self.MAX_RETRIES + 1):
            logger.info(f"Attempt {attempt}/{self.MAX_RETRIES} for {symbol}")
            
            result = self.bridge.send_market_order(
                symbol=symbol,
                direction=direction,
                volume=volume,
                sl=sl,
                tp=tp,
                deviation=deviation,
                comment=f"Agent_{attempt}"
            )
            
            last_result = result
            
            if result.success:
                logger.info(f"Success: #{result.ticket} at {result.price}")
                
                return ExecutionReport(
                    status=ExecutionStatus.SUCCESS,
                    order_result=result,
                    attempts=attempt,
                    final_price=result.price,
                    slippage_accepted=True,
                    alternative_action=None
                )
            
            # Failed - check if retryable
            error = result.error or ""
            
            if "No enough money" in error or "Trade disabled" in error:
                return ExecutionReport(
                    status=ExecutionStatus.REJECTED,
                    order_result=result,
                    attempts=attempt,
                    final_price=None,
                    slippage_accepted=False,
                    alternative_action="skip"
                )
            
            if attempt < self.MAX_RETRIES:
                time.sleep(self.RETRY_DELAY_MS / 1000 * attempt)
        
        return ExecutionReport(
            status=ExecutionStatus.FAILED,
            order_result=last_result,
            attempts=self.MAX_RETRIES,
            final_price=None,
            slippage_accepted=False,
            alternative_action="manual_review"
        )
    
    def emergency_close(self, symbol: Optional[str] = None, ticket: Optional[int] = None) -> Dict:
        """Emergency position closure"""
        if ticket:
            positions = [p for p in self.bridge.get_positions() if p.ticket == ticket]
        elif symbol:
            positions = self.bridge.get_positions(symbol)
        else:
            positions = self.bridge.get_positions()
        
        results = []
        
        for pos in positions:
            result = self.bridge.close_position(pos.ticket, percent=100)
            results.append({
                'ticket': pos.ticket,
                'symbol': pos.symbol,
                'profit': pos.profit,
                'closed': result.success
            })
        
        return {
            'positions_closed': len(results),
            'total_pnl': sum(r['profit'] for r in results),
            'results': results
        }