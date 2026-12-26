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
    let resumed = start + Duration::from_secs(600);
    let mut battle = BattleState::new();
    for event in [
        BattleFlowEvent::BattleActionable,
        BattleFlowEvent::AttackButtonTapped { at: start },
    ] {
        battle.transition(event);
    }
    battle.resume_after_pause(resumed);
    assert_eq!(battle.attack_screen_wait_started_at(), Some(resumed));

    battle.transition(BattleFlowEvent::AttackScreenDetected);
    battle.transition(BattleFlowEvent::AttackCardsSubmitted { at: start });
    battle.resume_after_pause(resumed);
    assert_eq!(battle.attack_submission_started_at(), Some(resumed));
    // Skipping animations continues on its usual interval.
    assert!(!battle.attack_animation_skip_due(Screen::Battle, false, resumed));
    let later = resumed + Duration::from_secs(1);
    assert!(battle.attack_animation_skip_due(Screen::Battle, false, later));

    battle.transition(BattleFlowEvent::PostAttackHudWaitStarted { at: start });
    battle.resume_after_pause(resumed);
    assert_eq!(battle.post_attack_hud_wait_started_at(), Some(resumed));
}
