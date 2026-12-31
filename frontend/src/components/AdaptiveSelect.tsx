import { Check, ChevronDown } from "lucide-react";
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
} from "react";
import { createPortal } from "react-dom";

export type AdaptiveSelectOption = {
  value: string;
  label: string;
  disabled?: boolean;
  group?: string;
};

type MenuPlacement = {
  top?: number;
  bottom?: number;
  left: number;
  width: number;
  maxHeight: number;
  direction: "bottom" | "top";
};

export type AdaptiveSelectProps = {
  value: string;
  options: AdaptiveSelectOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  placeholder?: string;
  ariaLabel?: string;
  ariaDescribedBy?: string;
  id?: string;
  testId?: string;
  className?: string;
  maxVisibleHeight?: number;
  minMenuWidth?: number;
};

export default function AdaptiveSelect({
  value,
  options,
  onChange,
  disabled = false,
  placeholder = "请选择…",
  ariaLabel,
  ariaDescribedBy,
  id,
  testId,
  className = "",
  maxVisibleHeight = 296,
  minMenuWidth = 0,
}: AdaptiveSelectProps) {
  const listboxId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [placement, setPlacement] = useState<MenuPlacement | null>(null);

  const selectedOption = useMemo(
    () => options.find((opt) => opt.value === value) ?? null,
    [options, value],
  );

  const groupedRenderList = useMemo(() => {
    const entries: Array<
      | { kind: "group"; label: string; key: string }
      | { kind: "option"; option: AdaptiveSelectOption; index: number }
    > = [];
    let lastGroup: string | undefined;
    options.forEach((option, index) => {
      if (option.group && option.group !== lastGroup) {
        entries.push({ kind: "group", label: option.group, key: `grp:${option.group}:${index}` });
        lastGroup = option.group;
      }
      entries.push({ kind: "option", option, index });
    });
    return entries;
  }, [options]);

  const computePlacement = useCallback((): MenuPlacement | null => {
    const trigger = triggerRef.current;
    if (!trigger) return null;
    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const gap = 6;
    const margin = 12;

    if (rect.bottom < 0 || rect.top > vh) {
      return null;
    }

    const spaceBelow = Math.max(0, vh - rect.bottom - gap - margin);
    const spaceAbove = Math.max(0, rect.top - gap - margin);
    const estimatedHeight = Math.min(maxVisibleHeight, Math.max(72, options.length * 36 + 16));
    const minComfortableBelow = Math.min(estimatedHeight, 184);

    // Strongly prefer opening downward beneath the trigger; only flip upward near the bottom edge
    const direction: "bottom" | "top" =
      spaceBelow >= minComfortableBelow || spaceBelow >= spaceAbove ? "bottom" : "top";

    const availableVertical = direction === "bottom" ? spaceBelow : spaceAbove;
    const maxHeight = Math.max(120, Math.min(maxVisibleHeight, Math.floor(availableVertical)));

    const maxAllowedWidth = Math.max(160, vw - margin * 2);
    const width = Math.min(maxAllowedWidth, Math.max(rect.width, minMenuWidth));
    const left = Math.max(margin, Math.min(rect.left, vw - margin - width));

    if (direction === "bottom") {
      return {
        direction,
        top: Math.round(rect.bottom + gap),
        left: Math.round(left),
        width: Math.round(width),
        maxHeight,
      };
    }
    return {
      direction,
      bottom: Math.round(vh - rect.top + gap),
      left: Math.round(left),
      width: Math.round(width),
      maxHeight,
    };
  }, [maxVisibleHeight, minMenuWidth, options.length]);

  useLayoutEffect(() => {
    if (!open) {
      setPlacement(null);
      return;
    }
    const next = computePlacement();
    if (!next) {
      setOpen(false);
      return;
    }
    setPlacement(next);
  }, [open, computePlacement]);

  // Scroll the selected item into view inside the dropdown container only (without jumping outer modal)
  useLayoutEffect(() => {
    if (!open || !placement) return;
    const menu = menuRef.current;
    if (!menu) return;
    const selectedEl = menu.querySelector<HTMLElement>('[aria-selected="true"]');
    if (!selectedEl) return;
    const itemTop = selectedEl.offsetTop;
    const itemBottom = itemTop + selectedEl.offsetHeight;
    const viewTop = menu.scrollTop;
    const viewBottom = viewTop + menu.clientHeight;
    if (itemTop < viewTop) {
      menu.scrollTop = Math.max(0, itemTop - 8);
    } else if (itemBottom > viewBottom) {
      menu.scrollTop = Math.max(0, itemBottom - menu.clientHeight + 8);
    }
  }, [open, placement]);

  useEffect(() => {
    if (!open) return;

    const handleReposition = (event: Event) => {
      if (event.type === "scroll" && menuRef.current && event.target instanceof Node) {
        if (menuRef.current.contains(event.target)) return;
      }
      const next = computePlacement();
      if (!next) {
        setOpen(false);
        return;
      }
      setPlacement(next);
    };

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };

    window.addEventListener("resize", handleReposition);
    window.addEventListener("scroll", handleReposition, true);
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown, true);
    return () => {
      window.removeEventListener("resize", handleReposition);
      window.removeEventListener("scroll", handleReposition, true);
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown, true);
    };
  }, [open, computePlacement]);

  useEffect(() => {
    if (disabled && open) setOpen(false);
  }, [disabled, open]);

  const findNextEnabledIndex = useCallback(
    (start: number, delta: 1 | -1) => {
      if (!options.length) return -1;
      for (let step = 0; step < options.length; step++) {
        const idx = (start + delta * (step + 1) + options.length) % options.length;
        if (!options[idx].disabled) return idx;
      }
      return -1;
    },
    [options],
  );

  const openMenu = useCallback(() => {
    if (disabled) return;
    const currentIdx = options.findIndex((opt) => opt.value === value && !opt.disabled);
    const firstEnabled = options.findIndex((opt) => !opt.disabled);
    setActiveIndex(currentIdx >= 0 ? currentIdx : firstEnabled);
    setOpen(true);
  }, [disabled, options, value]);

  const handleSelect = useCallback(
    (opt: AdaptiveSelectOption) => {
      if (opt.disabled) return;
      setOpen(false);
      if (opt.value !== value) {
        onChange(opt.value);
      }
      triggerRef.current?.focus();
    },
    [onChange, value],
  );

  const handleTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (!open) {
        openMenu();
      } else {
        setActiveIndex((prev) => findNextEnabledIndex(prev < 0 ? -1 : prev, 1));
      }
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) {
        openMenu();
      } else {
        setActiveIndex((prev) => findNextEnabledIndex(prev < 0 ? 0 : prev, -1));
      }
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!open) {
        openMenu();
      } else if (activeIndex >= 0 && options[activeIndex] && !options[activeIndex].disabled) {
        handleSelect(options[activeIndex]);
      }
    } else if (event.key === "Home" && open) {
      event.preventDefault();
      setActiveIndex(options.findIndex((opt) => !opt.disabled));
    } else if (event.key === "End" && open) {
      event.preventDefault();
      for (let idx = options.length - 1; idx >= 0; idx--) {
        if (!options[idx].disabled) {
          setActiveIndex(idx);
          break;
        }
      }
    } else if (event.key === "Tab" && open) {
      setOpen(false);
    }
  };

  const menuStyle: CSSProperties | undefined = placement
    ? {
        position: "fixed",
        left: placement.left,
        width: placement.width,
        maxHeight: placement.maxHeight,
        ...(placement.direction === "bottom"
          ? { top: placement.top }
          : { bottom: placement.bottom }),
      }
    : undefined;

  return (
    <>
      <button
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listboxId : undefined}
        aria-label={ariaLabel}
        aria-describedby={ariaDescribedBy}
        data-testid={testId}
        data-value={value}
        data-no-busy="true"
        disabled={disabled}
        className={`adaptive-select-trigger${open ? " is-open" : ""}${className ? ` ${className}` : ""}`}
        onClick={(event) => {
          event.stopPropagation();
          if (open) {
            setOpen(false);
          } else {
            openMenu();
          }
        }}
        onKeyDown={handleTriggerKeyDown}
      >
        <span className={`adaptive-select-value${!selectedOption ? " is-placeholder" : ""}`}>
          {selectedOption ? selectedOption.label : placeholder}
        </span>
        <ChevronDown size={15} className="adaptive-select-chevron" aria-hidden="true" />
      </button>
      {open &&
        placement &&
        createPortal(
          <div
            ref={menuRef}
            id={listboxId}
            role="listbox"
            aria-label={ariaLabel}
            data-placement={placement.direction}
            className={`adaptive-select-menu is-${placement.direction}`}
            style={menuStyle}
            onMouseDown={(event) => event.stopPropagation()}
            onClick={(event) => event.stopPropagation()}
          >
            {groupedRenderList.map((entry) => {
              if (entry.kind === "group") {
                return (
                  <div key={entry.key} className="adaptive-select-group" role="presentation">
                    {entry.label}
                  </div>
                );
              }
              const { option, index } = entry;
              const isSelected = option.value === value;
              const isActive = index === activeIndex;
              return (
                <button
                  key={`${option.value}:${index}`}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  data-value={option.value}
                  data-no-busy="true"
                  disabled={option.disabled}
                  className={`adaptive-select-option${isSelected ? " is-selected" : ""}${isActive ? " is-active" : ""}`}
                  onMouseEnter={() => {
                    if (!option.disabled) setActiveIndex(index);
                  }}
                  onClick={() => handleSelect(option)}
                >
                  <span className="adaptive-select-option-label">{option.label}</span>
                  {isSelected && <Check size={14} className="adaptive-select-check" aria-hidden="true" />}
                </button>
              );
            })}
          </div>,
          document.body,
        )}
    </>
  );
}
