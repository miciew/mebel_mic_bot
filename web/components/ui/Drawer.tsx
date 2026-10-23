"use client";
import { useEffect, useRef, type ReactNode } from "react";

export function Drawer({
  open,
  close,
  children,
}: {
  open: boolean;
  close: () => void;
  children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (open) element?.showModal();
    else element?.close();
    return () => element?.close();
  }, [open]);
  return (
    <dialog
      ref={dialog}
      className="filter-drawer"
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) close();
      }}
      aria-label="Фильтры каталога"
    >
      <div className="drawer-heading">
        <h2>Фильтры</h2>
        <button
          type="button"
          className="icon-button"
          onClick={close}
          aria-label="Закрыть фильтры"
        >
          ×
        </button>
      </div>
      {children}
    </dialog>
  );
}
