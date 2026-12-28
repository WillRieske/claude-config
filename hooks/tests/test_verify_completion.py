from verify_completion import claims_completion, has_evidence


def test_detects_completion_claims():
    assert claims_completion("H13 is ~80% done")
    assert claims_completion("All tasks finished ✅")
    assert not claims_completion("Here is the next step.")
    # A done-word next to a NON-work noun must not fire: the detector was
    # deliberately narrowed to require a task/plan/test-style noun nearby, so
    # ordinary prose and design/spec summaries no longer trip it. Do not
    # "fix" this back to a positive assertion.
    assert not claims_completion("The gate is now complete.")


def test_path_folder_names_are_not_claims():
    assert not claims_completion(
        "which of the 6 duplicate spec pairs to keep (Done/ or Plan written/)."
    )
    assert not claims_completion("keep Done/ or Plan written/?")
    assert not claims_completion("the Done/ folder has old tasks")


def test_negated_claims_are_not_claims():
    assert not claims_completion("the task is not done yet")
    assert not claims_completion("this feature isn't finished")
    assert not claims_completion("no tasks completed so far")
    # But affirmative claims still fire
    assert claims_completion("the task is done")
    assert claims_completion("all features completed")


def test_example_quoted_text_is_not_a_claim():
    assert not claims_completion('claims like "All tasks finished" still fire')
    assert not claims_completion("e.g. tasks completed")
    assert not claims_completion("such as `task is done`")
    assert not claims_completion('for example "feature implemented"')


def test_evidence_requires_counts_or_gitlog():
    assert has_evidence("7/7 checkboxes ticked; git log shows abc123")
    assert has_evidence("```\n$ git log --oneline\nabc123 feat: x\n```")
    assert not has_evidence("I'm confident it's done.")
