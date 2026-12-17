import { useRef } from 'react';
import * as CheckboxPrimitive from '@radix-ui/react-checkbox';
import { Check, Minus } from 'lucide-react';
import { twMerge } from 'tailwind-merge';

/** How the checkbox was changed: Shift held on the click selects a range in lists (see useRangeSelect). */
export interface CheckboxChange { shiftKey: boolean }

interface CheckboxProps {
  id?: string;
  checked: boolean | 'indeterminate';
  onCheckedChange: (checked: boolean, change: CheckboxChange) => void;
  ariaLabel?: string;
  disabled?: boolean;
  className?: string;
}

export function Checkbox({ id, checked, onCheckedChange, ariaLabel, disabled, className }: CheckboxProps) {
  // Radix reports only the new state; the click before it says whether Shift was held.
  const shift = useRef(false);
  return (
    <CheckboxPrimitive.Root
      checked={checked}
      id={id}
      onMouseDown={(event) => { if (event.shiftKey) event.preventDefault(); /* no text selection on Shift+click */ }}
      onClick={(event) => { shift.current = event.shiftKey; }}
      onCheckedChange={(value) => { const shiftKey = shift.current; shift.current = false; onCheckedChange(value === true, { shiftKey }); }}
      aria-label={ariaLabel}
      disabled={disabled}
      className={twMerge(
        'flex h-4 w-4 shrink-0 items-center justify-center rounded border border-zinc-600 bg-zinc-950 text-white outline-none transition-colors hover:border-zinc-500 focus:ring-2 focus:ring-blue-500/40 data-[state=checked]:border-blue-500 data-[state=checked]:bg-blue-600 disabled:cursor-not-allowed disabled:opacity-50',
        className,
      )}
    >
      <CheckboxPrimitive.Indicator>
        {checked === 'indeterminate' ? <Minus className="h-3 w-3" strokeWidth={3} /> : <Check className="h-3 w-3" strokeWidth={3} />}
      </CheckboxPrimitive.Indicator>
    </CheckboxPrimitive.Root>
  );
}
