import { useEffect, useState } from "react";
import { ApiError, Task, TaskInput, tasksApi } from "./api";

type FormState = {
  title: string;
  description: string;
  priority: string;
  completed: boolean;
};

function emptyForm(): FormState {
  return {
    title: "",
    description: "",
    priority: "",
    completed: false,
  };
}

function taskToForm(task: Task): FormState {
  return {
    title: task.title,
    description: task.description ?? "",
    priority: String(Number(task.priority)),
    completed: task.completed,
  };
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422) return "Invalid input.";
    if (error.status === 409) return "That value already exists.";
    return "Something went wrong.";
  }
  return "Something went wrong.";
}

export default function App() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [form, setForm] = useState<FormState>(emptyForm());
  const [editingId, setEditingId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadTasks() {
    const data = await tasksApi.list();
    setTasks(data);
  }

  useEffect(() => {
    void (async () => {
      try {
        setError(null);
        await loadTasks();
      } catch (err) {
        setError(errorMessage(err));
      }
    })();
  }, []);

  function resetForm() {
    setForm(emptyForm());
    setEditingId(null);
  }

  function handleChange(
    event: React.ChangeEvent<HTMLInputElement>
  ): void {
    const { name, type } = event.target;

    if (type === "checkbox") {
      setForm((current) => ({
        ...current,
        [name]: event.target.checked,
      }));
      return;
    }

    const value = event.target.value;
    setForm((current) => ({
      ...current,
      [name]: value,
    }));
  }

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();

    const trimmedTitle = form.title.trim();
    const priorityText = form.priority.trim();

    if (trimmedTitle.length === 0 || priorityText.length === 0) {
      setError("Invalid input.");
      return;
    }

    const priority = Number(priorityText);
    if (!Number.isInteger(priority) || priority < 1 || priority > 3) {
      setError("Invalid input.");
      return;
    }

    const payload: TaskInput = {
      title: trimmedTitle,
      description: form.description.trim() === "" ? null : form.description,
      priority,
      completed: form.completed,
    };

    try {
      setError(null);
      if (editingId === null) {
        await tasksApi.create(payload);
      } else {
        await tasksApi.update(editingId, payload);
      }
      await loadTasks();
      resetForm();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  function handleEdit(task: Task) {
    setError(null);
    setEditingId(task.id);
    setForm(taskToForm(task));
  }

  async function handleDelete(id: number) {
    try {
      setError(null);
      await tasksApi.remove(id);
      await loadTasks();
      if (editingId === id) {
        resetForm();
      }
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <section data-testid="tasks-section">
      <h1>Task Tracker</h1>

      <form data-testid="tasks-form" noValidate onSubmit={handleSubmit}>
        <div>
          <label>
            Title
            <input
              data-testid="tasks-input-title"
              name="title"
              type="text"
              value={form.title}
              onChange={handleChange}
            />
          </label>
        </div>

        <div>
          <label>
            Description
            <input
              data-testid="tasks-input-description"
              name="description"
              type="text"
              value={form.description ?? ""}
              onChange={handleChange}
            />
          </label>
        </div>

        <div>
          <label>
            Priority
            <input
              data-testid="tasks-input-priority"
              name="priority"
              type="number"
              value={form.priority}
              onChange={handleChange}
            />
          </label>
        </div>

        <div>
          <label>
            Completed
            <input
              data-testid="tasks-input-completed"
              name="completed"
              type="checkbox"
              checked={form.completed ?? false}
              onChange={handleChange}
            />
          </label>
        </div>

        <button data-testid="tasks-submit" type="submit">
          {editingId === null ? "Add Task" : "Update Task"}
        </button>
      </form>

      <div data-testid="tasks-error" aria-live="polite">
        {error}
      </div>

      <table data-testid="tasks-list">
        <thead>
          <tr>
            <th>ID</th>
            <th>Title</th>
            <th>Description</th>
            <th>Priority</th>
            <th>Completed</th>
            <th>Created At</th>
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {tasks.map((task) => (
            <tr key={task.id} data-testid="tasks-row">
              <td data-testid="tasks-id">{String(task.id)}</td>
              <td>{task.title}</td>
              <td>{task.description ?? ""}</td>
              <td>{String(Number(task.priority))}</td>
              <td>{task.completed ? "true" : "false"}</td>
              <td>{task.created_at}</td>
              <td>
                <button
                  data-testid="tasks-edit"
                  type="button"
                  onClick={() => handleEdit(task)}
                >
                  Edit
                </button>
                <button
                  data-testid="tasks-delete"
                  type="button"
                  onClick={() => void handleDelete(task.id)}
                >
                  Delete
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
