import { useState } from 'react';
import * as SelectPrimitive from '@radix-ui/react-select';
import { Check, ChevronDown } from 'lucide-react';
import { twMerge } from 'tailwind-merge';

export interface SelectOption {
  value: string;
  label: string;
  disabled?: boolean;
}

interface SelectProps {
  value: string;
  options: SelectOption[];
  onValueChange: (value: string) => void;
  placeholder?: string;
  ariaLabel?: string;
  disabled?: boolean;
  className?: string;
  contentClassName?: string;
}

export function Select({
  value,
  options,
  onValueChange,
  placeholder,
  ariaLabel,
  disabled,
  className,
  contentClassName,
}: SelectProps) {
  // Radix mounts every option even while the list is closed. A dialog with many dropdowns of
  // many options each then holds thousands of items and redraws them all: closed, only the
  // chosen option is mounted (the trigger shows its text), and the full list mounts on opening.
  const [open, setOpen] = useState(false);
  const mounted = open ? options : options.filter(option => option.value === value);
  return (
    <SelectPrimitive.Root value={value} onValueChange={onValueChange} disabled={disabled} open={open} onOpenChange={setOpen}>
      <SelectPrimitive.Trigger
        aria-label={ariaLabel}
        className={twMerge(
          'flex min-h-9 w-full items-center justify-between gap-2 rounded-lg border border-zinc-800 bg-zinc-950 px-3 py-2 text-left text-xs text-zinc-200 shadow-sm outline-none transition-colors hover:border-zinc-700 focus:border-blue-500 focus:ring-2 focus:ring-blue-500/20 data-[placeholder]:text-zinc-500 disabled:cursor-not-allowed disabled:opacity-50',
          className,
        )}
      >
        {/* The chosen option stays on one line; the full text is in the open list. */}
        <span className="min-w-0 flex-1 truncate"><SelectPrimitive.Value placeholder={placeholder} /></span>
        <SelectPrimitive.Icon className="shrink-0 text-zinc-500">
          <ChevronDown className="h-4 w-4" />
        </SelectPrimitive.Icon>
      </SelectPrimitive.Trigger>

      <SelectPrimitive.Portal>
        <SelectPrimitive.Content
          position="popper"
          sideOffset={5}
          collisionPadding={12}
          className={twMerge(
            'z-[500] max-h-72 min-w-[var(--radix-select-trigger-width)] overflow-hidden rounded-lg border border-zinc-700 bg-zinc-950 p-1 text-xs text-zinc-200 shadow-2xl shadow-black/60',
            contentClassName,
          )}
        >
          <SelectPrimitive.Viewport>
            {mounted.map(renderItem)}
          </SelectPrimitive.Viewport>
        </SelectPrimitive.Content>
      </SelectPrimitive.Portal>
    </SelectPrimitive.Root>
  );
}

function renderItem(option: SelectOption) {
  return (
    <SelectPrimitive.Item
      key={option.value}
      value={option.value}
      disabled={option.disabled}
      className={`relative flex cursor-default select-none items-center rounded-md py-2 pl-8 pr-3 outline-none data-[disabled]:pointer-events-none data-[highlighted]:bg-zinc-800 data-[highlighted]:text-white data-[disabled]:opacity-40`}
    >
      <span className={`absolute left-2.5 flex h-4 w-4 items-center justify-center text-blue-400`}>
        <SelectPrimitive.ItemIndicator>
          <Check className="h-3.5 w-3.5" />
        </SelectPrimitive.ItemIndicator>
      </span>
      <SelectPrimitive.ItemText>{option.label}</SelectPrimitive.ItemText>
    </SelectPrimitive.Item>
  );
}
