import type { CSSProperties, FC, ReactNode } from 'react';

export interface IconProps {
  size?: number | string;
  style?: CSSProperties;
  className?: string;
}

export type IconType = FC<IconProps>;

const SvgIcon: FC<IconProps & { children: ReactNode }> = ({
  size = '1em',
  style,
  className,
  children,
}) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth="2"
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
    focusable="false"
    className={className}
    style={{ display: 'inline-block', verticalAlign: 'middle', flexShrink: 0, ...style }}
  >
    {children}
  </svg>
);

export const FaNetworkWired: IconType = (props) => (
  <SvgIcon {...props}>
    <rect x="9" y="3" width="6" height="5" rx="1" />
    <rect x="2" y="16" width="6" height="5" rx="1" />
    <rect x="16" y="16" width="6" height="5" rx="1" />
    <path d="M12 8v4" />
    <path d="M5 16v-4h14v4" />
  </SvgIcon>
);

export const FaPlug: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M9 3v5" />
    <path d="M15 3v5" />
    <path d="M6 8h12v4a6 6 0 0 1-12 0V8z" />
    <path d="M12 18v3" />
  </SvgIcon>
);

export const FaInfoCircle: IconType = (props) => (
  <SvgIcon {...props}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 16v-4" />
    <path d="M12 8h.01" />
  </SvgIcon>
);

export const FaSlidersH: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M4 6h16" />
    <path d="M4 12h16" />
    <path d="M4 18h16" />
    <circle cx="9" cy="6" r="2" fill="currentColor" />
    <circle cx="15" cy="12" r="2" fill="currentColor" />
    <circle cx="10" cy="18" r="2" fill="currentColor" />
  </SvgIcon>
);

export const FaSave: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z" />
    <path d="M17 21v-7H7v7" />
    <path d="M7 3v5h8" />
  </SvgIcon>
);

export const FaPowerOff: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M18.36 6.64a9 9 0 1 1-12.73 0" />
    <path d="M12 2v10" />
  </SvgIcon>
);

export const FaUndoAlt: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M3 7v6h6" />
    <path d="M21 17a9 9 0 0 0-15-6.7L3 13" />
  </SvgIcon>
);

export const FaShieldAlt: IconType = (props) => (
  <SvgIcon {...props}>
    <path d="M12 2l7 4v6c0 5-3.5 8.5-7 10-3.5-1.5-7-5-7-10V6l7-4z" />
  </SvgIcon>
);
