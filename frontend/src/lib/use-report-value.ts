import { useCallback, useRef } from "react";

// Fast Refresh replays effects and invalidates useMemo, but preserves mounted refs.
export function useReportValue<T>() {
  const cached = useRef<{ dependencies: readonly unknown[]; value: T } | null>(null);
  return useCallback((dependencies: readonly unknown[], create: () => T, force = false): T => {
    const previous = cached.current;
    if (!force && previous && previous.dependencies.length === dependencies.length
        && dependencies.every((value, index) => Object.is(value, previous.dependencies[index]))) {
      return previous.value;
    }
    const value = create();
    cached.current = { dependencies: [...dependencies], value };
    return value;
  }, []);
}
