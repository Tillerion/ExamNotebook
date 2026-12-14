import * as React from "react"
import { Slot } from "@radix-ui/react-slot"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "../../lib/utils"

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-lg text-[length:var(--sn-type-label,13px)] font-medium transition-[color,background-color,border-color,opacity,transform] duration-150 active:scale-[0.97] active:duration-[45ms] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 cursor-pointer select-none",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground shadow-xs hover:opacity-92",
        secondary:
          "bg-card text-foreground border border-border hover:bg-muted/80",
        outline:
          "border border-border bg-transparent text-foreground hover:bg-muted/70",
        ghost: "text-muted-foreground hover:bg-muted/70 hover:text-foreground",
        destructive:
          "bg-destructive text-destructive-foreground hover:opacity-92",
      },
      size: {
        default: "h-[var(--sn-control,32px)] px-3",
        sm: "h-[var(--sn-control-compact,28px)] px-2.5 text-[length:var(--sn-type-meta,12px)]",
        lg: "h-[var(--sn-control-comfortable,36px)] px-4 text-[length:var(--sn-type-row,13.5px)]",
        icon: "size-[var(--sn-control,32px)]",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
)

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button"
    return (
      <Comp
        ref={ref}
        className={cn(buttonVariants({ variant, size, className }))}
        {...props}
      />
    )
  },
)
Button.displayName = "Button"
