// Generated from the frozen contract. Do not edit: regenerate from contract.json.

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown) {
    super(`API error ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { ...init, headers: { "Content-Type": "application/json" } });
  if (!res.ok) {
    let detail: unknown = null;
    try {
      detail = await res.json();
    } catch {
      detail = null;
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export interface TaskInput {
  title: string;
  description?: string | null;
  priority: number;
  completed: boolean;
}

export interface Task extends TaskInput {
  id: number;
  created_at: string;
}

export const tasksApi = {
  list: () => request<Task[]>("/api/tasks"),
  get: (id: number) => request<Task>(`/api/tasks/${id}`),
  create: (body: TaskInput) =>
    request<Task>("/api/tasks", { method: "POST", body: JSON.stringify(body) }),
  update: (id: number, body: TaskInput) =>
    request<Task>(`/api/tasks/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  remove: (id: number) => request<void>(`/api/tasks/${id}`, { method: "DELETE" }),
};
