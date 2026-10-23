"use client";
import { useEffect, useRef } from "react";
export function useIntersectionObserver(
  callback: () => void,
  enabled: boolean,
) {
  const target = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!enabled || !target.current || !("IntersectionObserver" in window))
      return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) callback();
      },
      { rootMargin: "450px" },
    );
    observer.observe(target.current);
    return () => observer.disconnect();
  }, [callback, enabled]);
  return target;
}
