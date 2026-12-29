import { cn } from "@/lib/utils";

export function Input({ className, type, ...props }) {
  return <input data-slot="input" type={type}
    className={cn(
      "flex h-9 w-full min-w-0 rounded-lg border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/40 disabled:opacity-50",
      className,
    )} {...props}/>;
}
