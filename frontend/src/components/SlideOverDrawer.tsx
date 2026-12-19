import type { ReactNode } from "react";

export interface SlideOverDrawerProps {
  title: string;
  subtitle: string;
  dialogLabel: string;
  closeLabel: string;
  onClose: () => void;
  children: ReactNode;
}

export function SlideOverDrawer({
  title,
  subtitle,
  dialogLabel,
  closeLabel,
  onClose,
  children,
}: SlideOverDrawerProps) {
  return (
    <div
      className="drawer-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <aside
        className="slide-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={dialogLabel}
      >
        <header className="slide-drawer__header">
          <div>
            <h2 className="slide-drawer__title">{title}</h2>
            <p className="slide-drawer__subtitle">{subtitle}</p>
          </div>
          <button
            type="button"
            className="btn-secondary"
            aria-label={closeLabel}
            onClick={onClose}
          >
            Close
          </button>
        </header>

        <div className="slide-drawer__body">{children}</div>
      </aside>
    </div>
  );
}
