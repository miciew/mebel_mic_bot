"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Interpretation, SearchResponse } from "@/types/api";
import { searchProducts } from "@/lib/api/search";
import { searchPhoto } from "@/lib/api/photo-search";
import { errorMessage, isAbort } from "@/lib/api/client";
import type { PhotoSubmission } from "./SearchProvider";

export function useUnifiedSearch(
  q: string,
  photoMode: boolean,
  submission: PhotoSubmission | null,
  interpretation?: Interpretation,
  categoryChoice?: string,
) {
  const [result, setResult] = useState<SearchResponse | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const abort = useRef<AbortController | null>(null),
    revision = useRef(0);
  const execute = useCallback(async () => {
    abort.current?.abort();
    const controller = new AbortController();
    abort.current = controller;
    const version = ++revision.current;
    setResult(null);
    setError("");
    if ((photoMode && !submission) || (!photoMode && !q)) {
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const value =
        photoMode && submission
          ? await searchPhoto(
              submission.image,
              submission.q,
              controller.signal,
              submission.interpretation,
              submission.categoryChoice,
            )
          : await searchProducts(
              q,
              controller.signal,
              interpretation,
              categoryChoice,
            );
      if (version === revision.current && !controller.signal.aborted)
        setResult(value);
    } catch (error) {
      if (
        !isAbort(error) &&
        !controller.signal.aborted &&
        version === revision.current
      )
        setError(errorMessage(error));
    } finally {
      if (version === revision.current) setLoading(false);
    }
  }, [q, photoMode, submission, interpretation, categoryChoice]);
  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (active) return execute();
    });
    return () => {
      active = false;
      abort.current?.abort();
    };
  }, [execute]);
  return { result, error, loading, retry: execute };
}
