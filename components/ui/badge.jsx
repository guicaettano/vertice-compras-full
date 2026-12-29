import { cva } from "class-variance-authority";
import { cn } from "@/lib/utils";

const badgeVariants = cva(
  "inline-flex w-fit shrink-0 items-center justify-center gap-1.5 rounded-full border px-2 py-0.5 text-[10px] leading-normal font-semibold whitespace-nowrap",
  {
    variants: {
      variant: {
        secondary: "border-neutral-300 bg-white text-neutral-700",
        neutral: "border-neutral-200 bg-neutral-100 text-neutral-700",
        success: "border-neutral-700 bg-neutral-700 text-white",
        warning: "border-neutral-400 border-dashed bg-neutral-100 text-neutral-900",
      },
    },
    defaultVariants: { variant: "secondary" },
  },
);

export function Badge({ className, variant = "secondary", ...props }) {
  return <span data-slot="badge" className={cn(badgeVariants({ variant }), className)} {...props}/>;
}
