"use client";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Icon } from "@/components/ui/Icon";
import type { FilterValue } from "@/types/api";

export function FilterSelect({
  name,
  label,
  defaultValue = "",
  options = [],
}: {
  name: string;
  label: string;
  defaultValue?: string;
  options?: FilterValue[];
}) {
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const search = useRef({ text: "", time: 0 });
  const [value, setValue] = useState(defaultValue);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  // Preserve a selected URL value even while facets are loading or unavailable.
  const items: { value: string; title: string; count?: number }[] = [
    { value: "", title: "Все варианты" },
    ...(value && !options.some((item) => item.value === value)
      ? [{ value, title: value }]
      : []),
    ...options.map((item) => ({ ...item, title: item.value })),
  ];
  const selected = items.find((item) => item.value === value)!;

  useEffect(() => {
    if (!open) return;
    function outside(event: PointerEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  useEffect(() => {
    if (open)
      document.getElementById(`${id}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [open, active, id]);

  function choose(index: number) {
    setValue(items[index].value);
    setOpen(false);
  }
  function toggle() {
    setActive(items.findIndex((item) => item.value === value));
    search.current.text = "";
    setOpen(!open);
  }
  function keyDown(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.key === "Tab") {
      setOpen(false);
      return;
    }
    if (event.key === "Escape" && open) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (open) choose(active);
      else toggle();
      return;
    }
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const current = open ? active : items.findIndex((item) => item.value === value);
      const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
        : Math.max(0, Math.min(items.length - 1, current + (event.key === "ArrowDown" ? 1 : -1)));
      setActive(next);
      setOpen(true);
      return;
    }
    if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      const now = Date.now();
      const text = (now - search.current.time < 700 ? search.current.text : "") + event.key.toLocaleLowerCase("ru");
      search.current = { text, time: now };
      const match = items.findIndex((item) => item.title.toLocaleLowerCase("ru").startsWith(text));
      if (match >= 0) {
        setActive(match);
        setOpen(true);
      }
    }
  }

  return (
    <div className="filter-select" ref={root}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}>
      <input type="hidden" name={name} value={value} />
      <button type="button" role="combobox" className="filter-select-trigger"
        aria-label={label} aria-haspopup="listbox" aria-expanded={open}
        aria-controls={`${id}-list`} aria-activedescendant={open ? `${id}-${active}` : undefined}
        onClick={toggle} onKeyDown={keyDown}>
        <span className="filter-select-title">{selected.title}</span>{" "}
        {selected.count !== undefined && <span className="filter-select-count">{selected.count} шт</span>}
        <Icon name="chevron" />
      </button>
      {open && (
        <ul id={`${id}-list`} role="listbox" aria-label={label} className="filter-select-options">
          {items.map((item, index) => (
            <li key={item.value} id={`${id}-${index}`} role="option"
              aria-selected={item.value === value} data-active={index === active}
              onPointerMove={() => setActive(index)}
              onPointerDown={(event) => event.preventDefault()}
              onClick={() => choose(index)}>
              <span className="filter-select-title">{item.title}</span>{" "}
              {item.count !== undefined && <span className="filter-select-count">{item.count} шт</span>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
