'use client';

import { useEffect, useRef } from 'react';

/**
 * Run `fn` now and then every `intervalMs`, but only while the tab is visible.
 *
 * A dashboard left open in a background tab used to poll the backend all day
 * (every request goes Vercel → Railway). Hidden tabs now stop polling, and the
 * data refreshes once as soon as the tab is shown again.
 */
export function usePolling(fn: () => unknown, intervalMs: number): void {
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    let timer: ReturnType<typeof setInterval> | null = null;
    const run = () => {
      void fnRef.current();
    };
    const start = () => {
      if (timer === null) timer = setInterval(run, intervalMs);
    };
    const stop = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const onVisibility = () => {
      if (document.hidden) {
        stop();
      } else {
        run();
        start();
      }
    };

    run();
    if (!document.hidden) start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [intervalMs]);
}
