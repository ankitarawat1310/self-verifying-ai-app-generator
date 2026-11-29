from playwright.sync_api import expect


def _row_by_title(page, title: str):
    return page.get_by_test_id("tasks-row").filter(has_text=title)


def test_ac_7_validation_and_duplicate_errors(page, unique):
    """The form shows clear validation messages for invalid title and priority inputs, and duplicate titles are shown as a duplicate error."""
    page.goto("/")

    baseline = page.get_by_test_id("tasks-list").inner_text()

    # Invalid title: whitespace only
    page.get_by_test_id("tasks-input-title").fill("   ")
    page.get_by_test_id("tasks-input-description").fill(unique("desc"))
    page.get_by_test_id("tasks-input-priority").fill("1")
    page.get_by_test_id("tasks-input-completed").uncheck()
    page.get_by_test_id("tasks-submit").click()

    error = page.get_by_test_id("tasks-error")
    expect(error).to_be_visible()
    expect(error).not_to_have_text("")

    page.reload()
    expect(page.get_by_test_id("tasks-list")).to_have_text(baseline, use_inner_text=True)

    # Invalid priority: outside 1 to 3
    page.get_by_test_id("tasks-input-title").fill(unique("Task"))
    page.get_by_test_id("tasks-input-description").fill(unique("desc"))
    page.get_by_test_id("tasks-input-priority").fill("4")
    page.get_by_test_id("tasks-input-completed").uncheck()
    page.get_by_test_id("tasks-submit").click()

    error = page.get_by_test_id("tasks-error")
    expect(error).to_be_visible()
    expect(error).not_to_have_text("")

    page.reload()
    expect(page.get_by_test_id("tasks-list")).to_have_text(baseline, use_inner_text=True)

    # Duplicate title
    title = unique("Duplicate Task")
    page.get_by_test_id("tasks-input-title").fill(title)
    page.get_by_test_id("tasks-input-description").fill(unique("desc"))
    page.get_by_test_id("tasks-input-priority").fill("1")
    page.get_by_test_id("tasks-input-completed").uncheck()
    page.get_by_test_id("tasks-submit").click()

    created_row = _row_by_title(page, title)
    expect(created_row).to_be_visible()

    page.get_by_test_id("tasks-input-title").fill(title)
    page.get_by_test_id("tasks-input-description").fill(unique("other-desc"))
    page.get_by_test_id("tasks-input-priority").fill("2")
    page.get_by_test_id("tasks-input-completed").uncheck()
    page.get_by_test_id("tasks-submit").click()

    error = page.get_by_test_id("tasks-error")
    expect(error).to_be_visible()
    expect(error).not_to_have_text("")


def test_ac_8_persist_after_refresh(page, unique):
    """After adding or editing a task, refreshing the page still shows the saved tasks and their completed status."""
    page.goto("/")

    title = unique("Persisted Task")

    page.get_by_test_id("tasks-input-title").fill(title)
    page.get_by_test_id("tasks-input-description").fill(unique("desc"))
    page.get_by_test_id("tasks-input-priority").fill("2")
    page.get_by_test_id("tasks-input-completed").uncheck()
    page.get_by_test_id("tasks-submit").click()

    row = _row_by_title(page, title)
    expect(row).to_be_visible()

    page.reload()
    row = _row_by_title(page, title)
    expect(row).to_be_visible()

    row.get_by_test_id("tasks-edit").click()
    expect(page.get_by_test_id("tasks-input-completed")).not_to_be_checked()

    page.get_by_test_id("tasks-input-completed").check()
    page.get_by_test_id("tasks-submit").click()

    row = _row_by_title(page, title)
    expect(row).to_be_visible()

    page.reload()
    row = _row_by_title(page, title)
    expect(row).to_be_visible()

    row.get_by_test_id("tasks-edit").click()
    expect(page.get_by_test_id("tasks-input-completed")).to_be_checked()
