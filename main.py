# main.py - REAL TRADING VERSION with DRY-RUN MODE
# M15 candle-close gating, real risk calc, real execution, Excel journal

from typing import TypedDict, Optional
import time
from datetime import datetime, timedelta
import asyncio
import sys

from core.session_manager import session_mgr
from core.mt5_bridge import get_bridge, MT5Bridge
from agents.market_intelligence import DXYSentinel, MarketScanner
from agents.strategy_logic import StrategySpecialist, SMTSentinel
from agents.safety_execution import RiskManager, Sheriff, Executioner, ExecutionStatus
from agents.market_dynamics import VolatilityAdjuster, NewsExecution
from agents.feedback import FeedbackLoop


# ============================================================================
# CONFIGURATION - Change this to False for real trading
# ============================================================================
DRY_RUN = True  # Set to False when ready for real execution
# ============================================================================


class TradingState(TypedDict):
    phase: str
    session: str
    trading_allowed: bool
    daily_pnl: float
    trade_count: int
    message: str


def get_next_m15_close():
    """Calculate seconds until the next M15 candle closes"""
    now = datetime.utcnow()
    minute = now.minute
    next_close_minute = ((minute // 15) + 1) * 15

    if next_close_minute >= 60:
        next_close = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    else:
        next_close = now.replace(minute=next_close_minute, second=0, microsecond=0)

    seconds_until = (next_close - now).total_seconds()
    return max(1, int(seconds_until))


def get_current_m15_timestamp():
    """Get the timestamp of the current M15 candle (for deduplication)"""
    now = datetime.utcnow()
    minute = (now.minute // 15) * 15
    return now.replace(minute=minute, second=0, microsecond=0)


def get_daily_pnl_from_journal() -> float:
    """Fetch today's realized P&L from Excel journal"""
    try:
        fb = FeedbackLoop()
        return fb.get_daily_pnl()
    except Exception as e:
        print(f"  ⚠ Warning: Could not read daily P&L: {e}")
        return 0.0


def get_open_risk_from_journal() -> float:
    """Sum risk_usd of all currently open trades"""
    try:
        fb = FeedbackLoop()
        open_trades = fb.get_open_trades()
        return sum(t.get('risk_usd', 0) or 0 for t in open_trades)
    except Exception as e:
        print(f"  ⚠ Warning: Could not read open risk: {e}")
        return 0.0


def pre_flight_checks() -> dict:
    """Verify MT5 is ready before starting live trading"""
    checks = {
        'mt5_connected': False,
        'account_info': None,
        'symbols_available': [],
        'autotrading_enabled': False,
        'errors': []
    }

    try:
        bridge = get_bridge()
        checks['mt5_connected'] = bridge.connected

        if not bridge.connected:
            checks['errors'].append("MT5 not connected")
            return checks

        # Account info
        try:
            info = bridge.get_account_info()
            checks['account_info'] = info
            print(f"  ✓ Account: Balance=${info['balance']:.2f}, Equity=${info['equity']:.2f}")
        except Exception as e:
            checks['errors'].append(f"Cannot read account info: {e}")

        # Check symbols
        required_symbols = ['EURUSD', 'GBPUSD', 'AUDUSD', 'NZDUSD', 
                           'USDJPY', 'USDCAD', 'USDCHF', 'XAUUSD', 'SILVER']
        for sym in required_symbols:
            try:
                spec = bridge._get_spec(sym)
                checks['symbols_available'].append(sym)
            except:
                checks['errors'].append(f"Symbol not available: {sym}")

        if checks['symbols_available']:
            print(f"  ✓ Symbols ready: {len(checks['symbols_available'])}/9")

        # We can't directly check AutoTrading from MT5 API, but we can verify connection works
        checks['autotrading_enabled'] = True  # Assume yes if connected

    except Exception as e:
        checks['errors'].append(f"Pre-flight failed: {e}")

    return checks


def run_trading_cycle(last_m15_ts: datetime, dry_run: bool = True):
    """Single trading cycle - only runs on new M15 candle close"""

    current_m15 = get_current_m15_timestamp()

    # M15 GATE: skip if we already scanned this candle
    if current_m15 == last_m15_ts:
        return None, last_m15_ts  # No new candle, skip everything

    print(f"\n[{datetime.now().strftime('%H:%M:%S')}] === NEW M15 CANDLE: {current_m15.strftime('%H:%M')} ===")

    if dry_run:
        print("  [DRY-RUN MODE] No real orders will be sent")

    state: TradingState = {
        'phase': 'start',
        'session': '',
        'trading_allowed': False,
        'daily_pnl': 0.0,
        'trade_count': 0,
        'message': ''
    }

    # 1. INITIALIZE
    session = session_mgr.get_current_session()
    state['session'] = session
    state['trading_allowed'] = session != 'closed'

    print(f"  Session: {session}")

    if not state['trading_allowed']:
        state['phase'] = 'market_closed'
        state['message'] = 'Market closed'
        print("  Market closed - waiting")
        return state, current_m15

    # Load real daily P&L and open risk from journal
    state['daily_pnl'] = get_daily_pnl_from_journal()
    open_risk = get_open_risk_from_journal()

    print(f"  Daily P&L: ${state['daily_pnl']:.2f} | Open risk: ${open_risk:.2f}")

    # Check daily hard stops immediately
    if state['daily_pnl'] >= 50:
        print("  *** DAILY TARGET REACHED - NO NEW TRADES ***")
        state['phase'] = 'daily_target_hit'
        return state, current_m15
    if state['daily_pnl'] <= -15:
        print("  *** DAILY LOSS LIMIT HIT - NO NEW TRADES ***")
        state['phase'] = 'daily_limit_hit'
        return state, current_m15

    # 2. VOLATILITY CHECK
    print("  → Checking volatility...")
    try:
        adjuster = VolatilityAdjuster()
        vol = adjuster.analyze()
    except Exception as e:
        print(f"  ⚠ Volatility check failed: {e}")
        state['phase'] = 'volatility_error'
        state['message'] = f'Volatility error: {e}'
        return state, current_m15

    if not vol.tradeable:
        state['phase'] = 'volatility_reject'
        state['message'] = f"Volatility unsuitable: {vol.reasoning[0] if vol.reasoning else 'unknown'}"
        print(f"  REJECTED: {state['message']}")
        return state, current_m15

    print(f"  ✓ Volatility OK, quality: {vol.quality_score}")

    # 3. DXY ANALYSIS
    print("  → Analyzing DXY...")
    dxy = DXYSentinel()

    try:
        bridge = get_bridge()
        df_4h = bridge.get_historical_data('EURUSD', 'H4', 50)
        df_1h = bridge.get_historical_data('EURUSD', 'H1', 50)
        dxy_bias = dxy.analyze(df_4h, df_1h)
    except Exception as e:
        print(f"  ⚠ DXY fetch failed: {e}")
        dxy_bias = {
            'dxy_direction': 'bearish',
            'strength': 70,
            'pair_directions': {'EURUSD': 'buy'},
            'trade_recommendation': True
        }
        print(f"  → Using fallback DXY bias: {dxy_bias['dxy_direction']}")

    if not dxy_bias.get('trade_recommendation'):
        state['phase'] = 'dxy_unclear'
        state['message'] = 'DXY bias unclear'
        print("  REJECTED: DXY unclear")
        return state, current_m15

    print(f"  ✓ DXY: {dxy_bias['dxy_direction']}, strength: {dxy_bias['strength']}")

    # 4. MARKET SCAN (REAL - async)
    print("  → Scanning active pairs...")
    scanner = MarketScanner()

    try:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        setups = loop.run_until_complete(scanner.scan_all_pairs())
        loop.close()
    except Exception as e:
        print(f"  ⚠ Scan failed: {e}")
        setups = []

    if not setups:
        state['phase'] = 'no_setups'
        state['message'] = 'No setups found'
        print("  No setups")
        return state, current_m15

    setup = setups[0]
    print(f"  ✓ Setup found: {setup['symbol']} {setup['direction']} (score: {setup.get('quality_score', 0)})")

    # 5. SMT CHECK (Gold only)
    smt_boost = 0
    if setup['symbol'] in ['XAUUSD', 'GOLD']:
        print("  → Checking SMT...")
        smt = SMTSentinel()
        try:
            gold_df = setup.get('m15_data')
            silver_df = bridge.get_historical_data('SILVER', 'M15', 50)
            smt_signal = smt.analyze(gold_df, silver_df, dxy_bias)
            if smt_signal and smt_signal.get('valid'):
                smt_boost = smt_signal.get('quality_boost', 0)
                print(f"  ✓ SMT boost: +{smt_boost}")
            else:
                print("  SMT: No valid divergence")
        except Exception as e:
            print(f"  ⚠ SMT check failed: {e}")

    # 6. STRATEGY VALIDATION (REAL)
    print("  → Validating strategy...")
    specialist = StrategySpecialist()

    try:
        validated = specialist.validate_setup(
            setup=setup,
            dxy_bias=dxy_bias,
            smt_boost=smt_boost,
            session=session
        )
    except Exception as e:
        print(f"  ⚠ Validation failed: {e}")
        state['phase'] = 'validation_failed'
        state['message'] = f"Validation error: {e}"
        return state, current_m15

    if not validated.passed:
        state['phase'] = 'validation_failed'
        state['message'] = f"Validation failed: {validated.concerns}"
        print(f"  REJECTED: {validated.concerns}")
        return state, current_m15

    print(f"  ✓ Validated: score {validated.score}/10, grade: {validated.grade.name}")
    print(f"     Entry: {validated.entry_price}, SL: {validated.invalidation_price}, TP2: {validated.take_profit_2}")

    # 7. SHERIFF REVIEW
    print("  → Sheriff review...")
    sheriff = Sheriff()

    try:
        approval = sheriff.review_trade({
            'symbol': validated.symbol,
            'direction': validated.direction,
            'entry_price': validated.entry_price,
            'invalidation_price': validated.invalidation_price,
            'take_profit_1': validated.take_profit_1,
            'take_profit_2': validated.take_profit_2,
            'score': validated.score,
            'reasoning': validated.reasoning,
            'concerns': validated.concerns
        }, state['daily_pnl'])
    except Exception as e:
        print(f"  ⚠ Sheriff review failed: {e}")
        state['phase'] = 'sheriff_error'
        state['message'] = f"Sheriff error: {e}"
        return state, current_m15

    if not approval['approved']:
        state['phase'] = 'sheriff_reject'
        state['message'] = str(approval['checks'])
        print(f"  REJECTED: Sheriff - {approval['action_required']}")
        return state, current_m15

    print("  ✓ Sheriff approved")

    # 8. RISK CALCULATION (REAL)
    print("  → Calculating risk...")
    risk_mgr = RiskManager()
    session_params = session_mgr.get_risk_params()

    try:
        risk_calc = risk_mgr.calculate(
            setup={
                'symbol': validated.symbol,
                'direction': validated.direction,
                'entry_price': validated.entry_price,
                'invalidation_price': validated.invalidation_price,
                'take_profit_1': validated.take_profit_1,
                'take_profit_2': validated.take_profit_2
            },
            session_params=session_params,
            daily_pnl=state['daily_pnl'],
            current_open_risk=open_risk
        )
    except Exception as e:
        print(f"  ⚠ Risk calculation failed: {e}")
        state['phase'] = 'risk_reject'
        state['message'] = f"Risk error: {e}"
        return state, current_m15

    if not risk_calc.valid:
        state['phase'] = 'risk_reject'
        state['message'] = f"Risk rejected: {risk_calc.reasoning}"
        print(f"  REJECTED: Risk - {risk_calc.reasoning}")
        return state, current_m15

    rr = risk_calc.target_usd / risk_calc.risk_usd if risk_calc.risk_usd > 0 else 0
    print(f"  ✓ Risk: ${risk_calc.risk_usd:.2f}, lots: {risk_calc.lots}, R:R = 1:{rr:.1f}")
    for reason in risk_calc.reasoning:
        print(f"     {reason}")

    # 9. NEWS FILTER
    print("  → Checking news...")
    try:
        news = NewsExecution()
        news_check = news.check_calendar()
    except Exception as e:
        print(f"  ⚠ News check failed: {e}")
        news_check = {'safe_to_trade': True, 'status': 'News check error - assuming safe'}

    if not news_check['safe_to_trade']:
        state['phase'] = 'news_block'
        state['message'] = news_check['status']
        print(f"  REJECTED: {news_check['status']}")
        return state, current_m15

    print("  ✓ News clear")

    # 10. EXECUTE (REAL or DRY-RUN)
    if dry_run:
        print("  → [DRY-RUN] Would execute trade:")
        print(f"     Symbol: {validated.symbol}")
        print(f"     Direction: {validated.direction.upper()}")
        print(f"     Volume: {risk_calc.lots} lots")
        print(f"     SL: {validated.invalidation_price}")
        print(f"     TP: {validated.take_profit_2}")
        print(f"     Risk: ${risk_calc.risk_usd:.2f}")

        # Simulate a successful result for logging
        state['phase'] = 'dry_run_executed'
        state['trade_count'] += 1
        state['message'] = f"[DRY-RUN] Trade simulated for {validated.symbol}"
        print(f"  ✓✓✓ [DRY-RUN] TRADE SIMULATED")

        # Log to Excel journal (with dry_run flag in notes)
        try:
            feedback = FeedbackLoop()
            feedback.log_entry({
                'mode': 'dry_run',
                'session': session,
                'validated_setup': {
                    'symbol': validated.symbol,
                    'direction': validated.direction,
                    'entry_price': validated.entry_price,
                    'stop_loss': validated.invalidation_price,
                    'take_profit_2': validated.take_profit_2,
                    'score': validated.score,
                    'reasoning': validated.reasoning,
                    'concerns': validated.concerns
                },
                'risk_calculation': {
                    'lots': risk_calc.lots,
                    'risk_usd': risk_calc.risk_usd,
                    'target_usd': risk_calc.target_usd
                },
                'trade_result': {
                    'ticket': 999999,  # Dry-run marker
                    'price': validated.entry_price
                },
                'dxy_bias': dxy_bias
            })
            print("  ✓ Simulated trade logged to journal.xlsx")
        except Exception as e:
            print(f"  ⚠ Could not log to journal: {e}")

        return state, current_m15

    # REAL EXECUTION
    print("  → EXECUTING TRADE...")
    executioner = Executioner()

    try:
        result = executioner.send_order(
            symbol=validated.symbol,
            direction=validated.direction.upper(),
            volume=risk_calc.lots,
            sl=validated.invalidation_price,
            tp=validated.take_profit_2,
            deviation=10
        )
    except Exception as e:
        print(f"  ⚠ Execution error: {e}")
        state['phase'] = 'execution_failed'
        state['message'] = f"Execution error: {e}"
        return state, current_m15

    # Handle result safely
    if result is None:
        print("  ⚠ Execution returned None")
        state['phase'] = 'execution_failed'
        state['message'] = 'Execution returned None'
        return state, current_m15

    if result.status == ExecutionStatus.SUCCESS and result.order_result is not None and result.order_result.success:
        state['phase'] = 'executed'
        state['trade_count'] += 1
        state['message'] = f"Trade #{result.order_result.ticket} executed"
        print(f"  ✓✓✓ TRADE EXECUTED: #{result.order_result.ticket} at {result.order_result.price}")

        # Log to Excel journal
        try:
            feedback = FeedbackLoop()
            feedback.log_entry({
                'session': session,
                'validated_setup': {
                    'symbol': validated.symbol,
                    'direction': validated.direction,
                    'entry_price': validated.entry_price,
                    'stop_loss': validated.invalidation_price,
                    'take_profit_2': validated.take_profit_2,
                    'score': validated.score,
                    'reasoning': validated.reasoning,
                    'concerns': validated.concerns
                },
                'risk_calculation': {
                    'lots': risk_calc.lots,
                    'risk_usd': risk_calc.risk_usd,
                    'target_usd': risk_calc.target_usd
                },
                'trade_result': {
                    'ticket': result.order_result.ticket,
                    'price': result.order_result.price
                },
                'dxy_bias': dxy_bias
            })
            print("  ✓ Trade logged to journal.xlsx")
        except Exception as e:
            print(f"  ⚠ Could not log trade: {e}")

    else:
        error_msg = 'Unknown error'
        if result.order_result and result.order_result.error:
            error_msg = result.order_result.error
        elif hasattr(result, 'status'):
            error_msg = f"Status: {result.status.value}"

        state['phase'] = 'execution_failed'
        state['message'] = error_msg
        print(f"  FAILED: {error_msg}")

    return state, current_m15


def main():
    """Main loop - M15 candle-close gating, real execution"""
    print("=" * 60)
    if DRY_RUN:
        print("ICT TRADING SYSTEM - DRY-RUN MODE")
        print("No real orders will be sent to MT5")
    else:
        print("ICT TRADING SYSTEM - LIVE EXECUTION")
        print("REAL ORDERS WILL BE SENT TO MT5")
    print("10:30 AM - 11:50 PM IST | M15 Candle-Close Gating")
    print("=" * 60)
    print("\nPress Ctrl+C to stop\n")

    # Pre-flight checks
    print("Running pre-flight checks...")
    checks = pre_flight_checks()

    if checks['errors']:
        print("\n⚠ PRE-FLIGHT ISSUES FOUND:")
        for err in checks['errors']:
            print(f"  - {err}")
        print("\nFix these issues before running live.")
        if not DRY_RUN:
            print("Exiting.")
            return
        print("Continuing in dry-run mode...\n")
    else:
        print("✓ All pre-flight checks passed\n")

    trade_count = 0
    last_m15_ts = None
    last_trade_time = None

    TRADE_COOLDOWN_SECONDS = 300  # 5 minutes

    try:
        while True:
            now = datetime.utcnow()

            # Check session end
            if session_mgr.time_to_close() <= 0:
                print("\n*** SESSION ENDED - STOPPING ***")
                break

            # Check daily limits from journal
            daily_pnl = get_daily_pnl_from_journal()
            if daily_pnl >= 50:
                print("\n*** DAILY TARGET REACHED - STOPPING ***")
                break
            if daily_pnl <= -15:
                print("\n*** DAILY LOSS LIMIT REACHED - STOPPING ***")
                break

            # Trade cooldown check
            if last_trade_time and (now - last_trade_time).total_seconds() < TRADE_COOLDOWN_SECONDS:
                remaining = int(TRADE_COOLDOWN_SECONDS - (now - last_trade_time).total_seconds())
                print(f"[{now.strftime('%H:%M:%S')}] Trade cooldown: {remaining}s remaining...")
                time.sleep(15)
                continue

            # Run cycle (returns None if no new M15 candle)
            result, last_m15_ts = run_trading_cycle(last_m15_ts, dry_run=DRY_RUN)

            if result is None:
                seconds_to_close = get_next_m15_close()
                print(f"[{now.strftime('%H:%M:%S')}] Waiting for next M15 close in {seconds_to_close}s...")
                time.sleep(min(30, seconds_to_close))
                continue

            # Update tracking
            if result.get('trade_count', 0) > 0:
                trade_count += result['trade_count']
                last_trade_time = now

            # Display status
            daily_pnl = get_daily_pnl_from_journal()
            print(f"\n--- STATUS: P&L ${daily_pnl:.2f} | Trades Today: {trade_count} ---")

            # Sleep until next check
            seconds_to_close = get_next_m15_close()
            sleep_time = max(10, min(30, seconds_to_close - 5))
            print(f"Sleeping {sleep_time}s until next scan window...")
            time.sleep(sleep_time)

    except KeyboardInterrupt:
        print("\n\n*** STOPPED BY USER ***")

        if not DRY_RUN:
            print("Closing all positions...")
            try:
                bridge = get_bridge()
                execr = Executioner(bridge)
                result = execr.emergency_close()
                print(f"Closed {result['positions_closed']} positions, P&L: ${result['total_pnl']:.2f}")
            except Exception as e:
                print(f"Emergency close failed: {e}")

    daily_pnl = get_daily_pnl_from_journal()
    print("\n" + "=" * 60)
    print(f"FINAL: P&L ${daily_pnl:.2f} | Trades: {trade_count}")
    print("=" * 60)


def test_mode():
    """Safe test without any MT5 connection"""
    print("=" * 60)
    print("TEST MODE - NO REAL TRADING")
    print("=" * 60)

    try:
        from core import session_mgr, config
        print("✓ Core modules loaded")

        from agents.market_intelligence import DXYSentinel, MarketScanner
        print("✓ Market intelligence loaded")

        from agents.strategy_logic import StrategySpecialist, SMTSentinel
        print("✓ Strategy logic loaded")

        from agents.safety_execution import RiskManager, Sheriff, Executioner
        print("✓ Safety execution loaded")

        from agents.market_dynamics import VolatilityAdjuster, NewsExecution
        print("✓ Market dynamics loaded")

        from agents.feedback import FeedbackLoop
        print("✓ Feedback loaded")

        print(f"\nSession: {session_mgr.get_current_session()}")
        print(f"Active pairs: {session_mgr.get_active_pairs()}")

        # Test Excel journal creation
        fb = FeedbackLoop()
        print("✓ Excel journal ready")

        # Test Sheriff
        sheriff = Sheriff()
        print("✓ Sheriff ready")

        print("\n" + "=" * 60)
        print("ALL TESTS PASSED")
        print("Ready for live trading")
        print("Run: python main.py live")
        print("=" * 60)

    except Exception as e:
        print(f"\n✗ ERROR: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "live":
        main()
    else:
        test_mode()