"use client";
import Image from "next/image";
import { useState } from "react";

export function ProductImage({
  src,
  name,
  eager = false,
}: {
  src?: string;
  name: string;
  eager?: boolean;
}) {
  const [failed, setFailed] = useState(false);
  return (
    <Image
      src={!failed && src ? src : "/product-placeholder.svg"}
      alt={name || "Мебель"}
      fill
      sizes="(max-width: 600px) 90vw, (max-width: 1024px) 45vw, 30vw"
      unoptimized
      loading={eager ? "eager" : "lazy"}
      onError={() => setFailed(true)}
    />
  );
}
