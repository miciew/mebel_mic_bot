"use client";
import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "./Icon";

export function Drawer({
  open,
  close,
  children,
  title = "Фильтры",
  label = "Фильтры каталога",
}: {
  open: boolean;
  close: () => void;
  children: ReactNode;
  title?: string;
  label?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!open) {
      element.close();
      return;
    }
    const previousFocus = document.activeElement;
    element.showModal();
    return () => {
      element.close();
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected)
        previousFocus.focus();
    };
  }, [open]);
  return (
    <dialog
      ref={dialog}
      className="filter-drawer"
      onKeyDown={(event) => {
        if (event.key !== "Tab") return;
        const controls = Array.from(
          event.currentTarget.querySelectorAll<HTMLElement>(
            "a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex='0']",
          ),
        ).filter((control) => control.getClientRects().length > 0);
        const first = controls[0],
          last = controls[controls.length - 1];
        if (!first || !last) return;
        if (
          event.shiftKey &&
          (document.activeElement === first ||
            document.activeElement === event.currentTarget)
        ) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }}
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) close();
      }}
      aria-label={label}
    >
      <div className="drawer-heading">
        <h2>{title}</h2>
        <button
          type="button"
          className="icon-button"
          onClick={close}
          aria-label={title === "Фильтры" ? "Закрыть фильтры" : "Закрыть меню"}
        >
          <Icon name="close" />
        </button>
      </div>
      {children}
    </dialog>
  );
}
