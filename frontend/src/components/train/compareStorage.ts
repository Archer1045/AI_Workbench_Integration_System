// 对比出图的本地存储：任务 id、上次结果、最近组合
import type { CompareJob } from '../../api';

export const COMPARE_TASK_KEY = 'rider-studio:compare-task-v1';
export const COMPARE_LAST_KEY = 'rider-studio:compare-last-v1';
export const RECENT_COMPARE_COMBOS_KEY = 'rider-studio:train-recent-compares-v1';

export function loadStoredStringArray(key: string): string[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '[]') as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === 'string');
  } catch {
    return [];
  }
}

export function loadStoredStringMatrix(key: string): string[][] {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '[]') as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((combo): combo is string[] => Array.isArray(combo))
      .map((combo) => combo.filter((item): item is string => typeof item === 'string'))
      .filter((combo) => combo.length > 0)
      .slice(0, 5);
  } catch {
    return [];
  }
}

export function saveStoredValue(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // 隐私模式或存储满时静默失败
  }
}

export function saveCompareTask(jobId: string): void {
  try {
    localStorage.setItem(COMPARE_TASK_KEY, JSON.stringify({ jobId }));
  } catch {
    // 忽略存储失败
  }
}

export function loadCompareTask(): string {
  try {
    const raw = localStorage.getItem(COMPARE_TASK_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as { jobId?: string };
      if (parsed?.jobId) return parsed.jobId;
    }
  } catch {
    // 忽略解析失败
  }
  return '';
}

export function clearCompareTask(): void {
  try {
    localStorage.removeItem(COMPARE_TASK_KEY);
  } catch {
    // 忽略存储失败
  }
}

export function saveCompareLast(job: CompareJob): void {
  try {
    localStorage.setItem(
      COMPARE_LAST_KEY,
      JSON.stringify({
        v: 1,
        job_id: job.job_id,
        status: job.status,
        total: job.total,
        done: job.done,
        results: job.results || [],
        error: job.error ?? null,
      }),
    );
  } catch {
    // 忽略存储失败
  }
}

export function loadCompareLast(): CompareJob | null {
  try {
    const raw = localStorage.getItem(COMPARE_LAST_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<CompareJob> & { v?: number };
    if (parsed?.v !== 1 || !Array.isArray(parsed.results)) return null;
    return {
      job_id: parsed.job_id || '',
      status:
        parsed.status === 'error' || parsed.status === 'stopped' ? parsed.status : ('done' as const),
      total: Number(parsed.total) || 0,
      done: Number(parsed.done) || 0,
      results: parsed.results,
      error: parsed.error ?? null,
    };
  } catch {
    return null;
  }
}

export function clearCompareLast(): void {
  try {
    localStorage.removeItem(COMPARE_LAST_KEY);
  } catch {
    // 忽略存储失败
  }
}
