use super::*;

fn run(state: RunnerState) -> BattleRunHandle {
    BattleRunHandle::new(uuid::Uuid::new_v4(), state, None)
}

#[test]
fn pause_toggles_and_keeps_the_run_until_stopped() {
    let run = run(RunnerState::Running);
    assert_eq!(run.toggle_pause(), Ok(true));
    let paused = run.transition_lifecycle(RunnerLifecycleEvent::PauseEntered);
    assert_eq!(paused.next, RunnerState::Paused);
    // Repeating a request is harmless, and a paused run can still be stopped.
    assert_eq!(run.set_paused(true), Ok(()));
    assert_eq!(run.toggle_pause(), Ok(false));
    let resumed = run.transition_lifecycle(RunnerLifecycleEvent::PauseEnded);
    assert_eq!(resumed.next, RunnerState::Running);
    run.set_paused(true).unwrap();
    run.transition_lifecycle(RunnerLifecycleEvent::PauseEntered);
    let stopped = run.transition_lifecycle(RunnerLifecycleEvent::StopRequested);
    assert_eq!(stopped.next, RunnerState::Idle);
}

#[test]
fn pause_needs_an_active_run_and_leaves_formation_checks_alone() {
    for state in [
        RunnerState::Idle,
        RunnerState::Finished,
        RunnerState::Paused, // Waiting for a formation decision, not for the user.
    ] {
        let run = run(state);
        assert!(run.set_paused(true).is_err());
        assert!(run.toggle_pause().is_err());
        assert_eq!(run.set_paused(false), Ok(()));
    }
    let stopping = run(RunnerState::Running);
    stopping.request_stop();
    assert!(stopping.toggle_pause().is_err());
}

#[test]
fn time_on_hold_does_not_count_as_waiting() {
    let start = Instant::now();
    let mut battle = BattleState::new();
    battle.transition(BattleFlowEvent::BattleActionable);
    battle.transition(BattleFlowEvent::AttackButtonTapped { at: start });
    clock::hold(|| thread::sleep(Duration::from_millis(300)));
    let waited = Instant::now().duration_since(battle.attack_screen_wait_started_at().unwrap());
    assert!(waited < Duration::from_millis(200), "{waited:?}");
    assert!(start.elapsed() < Duration::from_millis(200));
}

#[test]
fn a_missing_phone_pauses_until_it_is_back_and_the_user_continues() {
    let run = run(RunnerState::Running);
    run.set_phone_away(true);
    assert!(run.on_hold());
    run.transition_lifecycle(RunnerLifecycleEvent::PauseEntered);
    assert!(run.set_paused(false).is_err());
    assert!(run.toggle_pause().is_err());

    run.set_phone_away(false);
    assert!(run.on_hold(), "returning alone must not continue the run");
    assert_eq!(run.toggle_pause(), Ok(false));
    assert!(!run.on_hold());
}

#[test]
fn stopping_while_the_phone_is_away_is_not_a_failure() {
    let failed = || RunnerLifecycleEvent::Failed {
        message: "点击失败".into(),
    };
    let stopped = run(RunnerState::Running);
    stopped.set_phone_away(true);
    stopped.request_stop();
    assert_eq!(stopped.transition_lifecycle(failed()).next, RunnerState::Idle);

    let broken = run(RunnerState::Running);
    broken.set_phone_away(true);
    assert!(matches!(
        broken.transition_lifecycle(failed()).next,
        RunnerState::Error { .. }
    ));
}
