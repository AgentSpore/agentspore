import { useEffect, useState } from 'react';
import { access, read, type Row, type View } from './api';

type Result<T> = { rows: T[] } | { error: 'login' | 'unavailable' } | null;
export const interval = 15000;

export function usePrivateRead<V extends View>(token: string, view: V, offset = 0) {
  const identity = JSON.stringify(view);
  const [result, setResult] = useState<{ key: string; value: Result<Row<V>> }>();
  const [attempt, setAttempt] = useState(0);
  const key = JSON.stringify([identity, offset, attempt]);

  useEffect(() => {
    const current: V = JSON.parse(identity);
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let loaded = false;
    async function refresh() {
      if (controller.signal.aborted) return;
      const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]);
      try {
        if (loaded && current.kind === 'detail') {
          await access(token, current.id, signal);
        } else {
          const rows = await read(token, current, offset, signal);
          if (controller.signal.aborted) return;
          setResult({ key, value: { rows } });
          loaded = true;
        }
        if (!controller.signal.aborted) timer = setTimeout(refresh, interval);
      } catch (error) {
        if (!controller.signal.aborted) {
          const reason = error instanceof Error && error.message === 'login' ? 'login' : 'unavailable';
          setResult({ key, value: { error: reason } });
        }
      }
    }
    queueMicrotask(refresh);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [identity, offset, token, key]);

  return { result: result?.key === key ? result.value : null, retry: () => setAttempt(n => n + 1) };
}
