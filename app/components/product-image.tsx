import { useState } from "react";
import { UtensilsCrossed } from "lucide-react";

type Props = { src?: string; alt: string; className?: string };

export function ProductImage({ src, alt, className }: Props) {
  const [failed, setFailed] = useState("");
  if (src && src !== failed) {
    return <img className={className} src={src} alt={alt} onError={() => setFailed(src)} />;
  }
  return (
    <div className={["product-image-placeholder", className].filter(Boolean).join(" ")} aria-hidden="true">
      <UtensilsCrossed strokeWidth={1.25} />
    </div>
  );
}
