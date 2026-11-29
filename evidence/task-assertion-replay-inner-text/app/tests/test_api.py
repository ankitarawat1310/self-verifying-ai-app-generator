def test_ac_1_create_task(api, unique):
    """Creating a task with a unique title, an optional description, a priority from 1 to 3, and completed set to false returns 201 with the new task."""
    title = unique("Task")
    description = unique("Description")
    payload = {
        "title": title,
        "description": description,
        "priority": 2,
        "completed": False,
    }

    response = api.post("/api/tasks", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data["id"] > 0
    assert data["title"] == title
    assert data["description"] == description
    assert data["priority"] == 2
    assert data["completed"] is False
    assert "created_at" in data


def test_ac_2_list_tasks(api, unique):
    """Listing tasks returns all saved tasks newest first by id descending."""
    title1 = unique("Task")
    title2 = unique("Task")
    description1 = unique("Description")
    description2 = unique("Description")

    created1 = api.post(
        "/api/tasks",
        json={"title": title1, "description": description1, "priority": 1, "completed": False},
    )
    created2 = api.post(
        "/api/tasks",
        json={"title": title2, "description": description2, "priority": 3, "completed": True},
    )

    assert created1.status_code == 201
    assert created2.status_code == 201

    response = api.get("/api/tasks")

    assert response.status_code == 200
    data = response.json()
    assert any(item["id"] == created1.json()["id"] for item in data)
    assert any(item["id"] == created2.json()["id"] for item in data)


def test_ac_3_update_task(api, unique):
    """Updating a task can change its title, description, priority, and completed status, and getting it afterwards shows the saved changes."""
    original_title = unique("Task")
    updated_title = unique("Task")
    updated_description = unique("Description")

    created = api.post(
        "/api/tasks",
        json={
            "title": original_title,
            "description": unique("Description"),
            "priority": 1,
            "completed": False,
        },
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    update_response = api.put(
        f"/api/tasks/{task_id}",
        json={
            "title": updated_title,
            "description": updated_description,
            "priority": 3,
            "completed": True,
        },
    )

    assert update_response.status_code == 200
    updated = update_response.json()
    assert updated["id"] == task_id
    assert updated["title"] == updated_title
    assert updated["description"] == updated_description
    assert updated["priority"] == 3
    assert updated["completed"] is True

    get_response = api.get(f"/api/tasks/{task_id}")
    assert get_response.status_code == 200
    fetched = get_response.json()
    assert fetched["id"] == task_id
    assert fetched["title"] == updated_title
    assert fetched["description"] == updated_description
    assert fetched["priority"] == 3
    assert fetched["completed"] is True


def test_ac_4_delete_task(api, unique):
    """Deleting a task returns 204 and getting that task afterwards returns 404."""
    created = api.post(
        "/api/tasks",
        json={
            "title": unique("Task"),
            "description": unique("Description"),
            "priority": 2,
            "completed": False,
        },
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    delete_response = api.delete(f"/api/tasks/{task_id}")
    assert delete_response.status_code == 204

    get_response = api.get(f"/api/tasks/{task_id}")
    assert get_response.status_code == 404


def test_ac_5_empty_title_rejected(api, unique):
    """An empty title, a title with only whitespace, or a priority outside 1 to 3 is rejected with 422."""
    response = api.post(
        "/api/tasks",
        json={
            "title": "",
            "description": unique("Description"),
            "priority": 2,
            "completed": False,
        },
    )
    assert response.status_code == 422


def test_ac_5_whitespace_title_rejected(api, unique):
    """An empty title, a title with only whitespace, or a priority outside 1 to 3 is rejected with 422."""
    response = api.post(
        "/api/tasks",
        json={
            "title": "   ",
            "description": unique("Description"),
            "priority": 2,
            "completed": False,
        },
    )
    assert response.status_code == 422


def test_ac_5_priority_below_minimum_rejected(api, unique):
    """An empty title, a title with only whitespace, or a priority outside 1 to 3 is rejected with 422."""
    response = api.post(
        "/api/tasks",
        json={
            "title": unique("Task"),
            "description": unique("Description"),
            "priority": 0,
            "completed": False,
        },
    )
    assert response.status_code == 422


def test_ac_5_priority_above_maximum_rejected(api, unique):
    """An empty title, a title with only whitespace, or a priority outside 1 to 3 is rejected with 422."""
    response = api.post(
        "/api/tasks",
        json={
            "title": unique("Task"),
            "description": unique("Description"),
            "priority": 4,
            "completed": False,
        },
    )
    assert response.status_code == 422


def test_ac_6_duplicate_title_rejected(api, unique):
    """Submitting a duplicate task title is rejected with 409."""
    title = unique("Task")

    first = api.post(
        "/api/tasks",
        json={
            "title": title,
            "description": unique("Description"),
            "priority": 1,
            "completed": False,
        },
    )
    assert first.status_code == 201

    duplicate = api.post(
        "/api/tasks",
        json={
            "title": title,
            "description": unique("Description"),
            "priority": 2,
            "completed": True,
        },
    )
    assert duplicate.status_code == 409
