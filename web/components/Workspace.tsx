import Link from "next/link";
import type { ReactNode } from "react";
import { ConsoleIcon, type IconName } from "./ConsoleIcon";

export function PageHeading({
  title,
  hint,
  icon,
  children,
}: {
  title: ReactNode;
  hint?: string;
  icon?: IconName;
  children: ReactNode;
}) {
  return (
    <header className="dd-row dd-heading dd-page-heading">
      <div className={icon ? "dd-title-block" : undefined}>
        {icon && <span className="dd-title-mark"><ConsoleIcon name={icon} size={23} /></span>}
        <h1>{title}</h1>
        {hint && <p>{hint}</p>}
      </div>
      <div className="dd-actions">{children}</div>
    </header>
  );
}

export function ViewTabs<T extends string>({
  label,
  items,
  active,
  onChange,
}: {
  label: string;
  items: readonly (readonly [T, string])[];
  active: T;
  onChange: (key: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="dd-views">
      {items.map(([key, title]) => (
        <button
          type="button"
          key={key}
          aria-pressed={key === active}
          onClick={() => onChange(key)}
        >
          {title}
        </button>
      ))}
    </div>
  );
}

export type Stat = [
  icon: IconName,
  label: string,
  value: ReactNode,
  hint: string,
  target?: "/investigate" | "/alerts" | (() => void),
];

type Motif = "orbit" | "dial" | "layers" | "signal" | "flux" | "prism" | "verified" | "scope";

export function StatGrid({ cards, motifs }: {
  cards: Stat[];
  motifs?: readonly [Motif, Motif, Motif, Motif];
}) {
  return (
    <div className="dd-kpis">
      {cards.map(([icon, label, value, hint, target], index) => {
        const content = (
          <>
            <span className="dd-stat-text">
              <span className="dd-stat-label"><ConsoleIcon name={icon} size={16} />{label}</span>
              <strong>
                {typeof value === "number"
                  ? value.toLocaleString("zh-CN")
                  : (value ?? "—")}
              </strong>
              <small>{hint}</small>
            </span>
            <span className="dd-stat-art" data-symbol={icon} data-motif={motifs?.[index]} aria-hidden="true" />
          </>
        );
        if (!target)
          return (
            <div className="dd-card dd-stat" key={label}>
              {content}
            </div>
          );
        return typeof target === "string" ? (
          <Link key={label} className="dd-card dd-stat" href={target}>
            {content}
          </Link>
        ) : (
          <button
            key={label}
            type="button"
            className="dd-card dd-stat"
            onClick={target}
          >
            {content}
          </button>
        );
      })}
    </div>
  );
}

export function QuietState({
  icon,
  children,
}: {
  icon: IconName;
  children: ReactNode;
}) {
  return (
    <div className="dd-quiet" data-illustration={icon}>
      <span>
        <ConsoleIcon name={icon} size={23} />
      </span>
      <div>{children}</div>
    </div>
  );
}
