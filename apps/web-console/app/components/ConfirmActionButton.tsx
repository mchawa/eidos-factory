import type { VariantProps } from "class-variance-authority";
import type * as React from "react";
import { useState } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "~/components/ui/alert-dialog";
import { Button, type buttonVariants } from "~/components/ui/button";

export function ConfirmActionButton({
  id,
  triggerLabel,
  triggerAriaLabel,
  triggerTitle,
  triggerIcon,
  variant = "destructive",
  size = "sm",
  disabled = false,
  open: controlledOpen,
  onOpenChange: controlledOnOpenChange,
  dialogTitle,
  dialogDescription,
  confirmLabel,
  cancelLabel = "Cancel",
  onConfirm,
}: {
  id?: string;
  triggerLabel?: React.ReactNode;
  triggerAriaLabel?: string;
  triggerTitle?: string;
  triggerIcon?: React.ReactNode;
  variant?: VariantProps<typeof buttonVariants>["variant"];
  size?: VariantProps<typeof buttonVariants>["size"];
  disabled?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  dialogTitle: string;
  dialogDescription: string;
  confirmLabel: string;
  cancelLabel?: string;
  onConfirm: () => void;
}) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const open = controlledOpen ?? uncontrolledOpen;
  const setOpen = controlledOnOpenChange ?? setUncontrolledOpen;

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger asChild>
        <Button
          id={id}
          type="button"
          variant={variant}
          size={size}
          disabled={disabled}
          aria-label={triggerAriaLabel}
          title={triggerTitle}
        >
          {triggerIcon}
          {triggerLabel}
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{dialogTitle}</AlertDialogTitle>
          <AlertDialogDescription>{dialogDescription}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{cancelLabel}</AlertDialogCancel>
          <AlertDialogAction
            disabled={disabled}
            onClick={() => {
              setOpen(false);
              onConfirm();
            }}
          >
            {confirmLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
