const originalLogo = new URL('./softline-solutions-rgb.png', import.meta.url).href;

type BrandMarkProps = {
  className?: string;
  width?: number;
};

/** Full-colour mark supplied by Softline for a white background. */
export function BrandMark({ className, width = 164 }: BrandMarkProps) {
  return (
    <img
      src={originalLogo}
      alt="Софтлайн Решения"
      className={className}
      width={2000}
      height={442}
      style={{ width, maxWidth: '100%', height: 'auto', display: 'block' }}
    />
  );
}
