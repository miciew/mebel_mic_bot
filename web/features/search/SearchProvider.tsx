"use client";
import { createContext, useContext, useState, type ReactNode } from "react";
import type { Interpretation } from "@/types/api";

export interface PhotoSubmission {
  image: File;
  q: string;
  interpretation?: Interpretation;
  categoryChoice?: string;
}
interface PhotoState {
  photo: File | null;
  setPhoto: (photo: File | null) => void;
  caption: string;
  submission: PhotoSubmission | null;
  submitPhoto: (
    q: string,
    interpretation?: Interpretation,
    categoryChoice?: string,
  ) => void;
}
const Context = createContext<PhotoState | null>(null);
export function SearchProvider({ children }: { children: ReactNode }) {
  const [photo, setPhoto] = useState<File | null>(null);
  const [caption, setCaption] = useState("");
  const [submission, setSubmission] = useState<PhotoSubmission | null>(null);
  function choose(file: File | null) {
    setPhoto(file);
    setSubmission(null);
  }
  function submitPhoto(
    q: string,
    interpretation?: Interpretation,
    categoryChoice?: string,
  ) {
    setCaption(q);
    if (photo)
      setSubmission({ image: photo, q, interpretation, categoryChoice });
  }
  return (
    <Context.Provider
      value={{ photo, setPhoto: choose, caption, submission, submitPhoto }}
    >
      {children}
    </Context.Provider>
  );
}
export function usePhotoState() {
  const state = useContext(Context);
  if (!state) throw new Error("SearchProvider is missing");
  return state;
}
