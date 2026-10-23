"use client";
import Image from "next/image";
import { useState } from "react";

type Props = { src?: string; name: string; eager?: boolean };
function ImageLoader({ src, name, eager = false }: Props) {
  const [status, setStatus] = useState<"loading" | "loaded" | "failed">(
    "loading",
  );
  const fallback = !src || status === "failed";
  return (
    <span
      className={`product-image ${!fallback && status === "loading" ? "image-loading" : ""}`}
      aria-busy={!fallback && status === "loading"}
    >
      {!fallback && status === "loading" && (
        <span className="image-skeleton" aria-hidden="true" />
      )}
      <Image
        src={fallback ? "/product-placeholder.svg" : src}
        alt={name || "Мебель"}
        fill
        sizes="(max-width: 600px) 46vw, (max-width: 1024px) 45vw, 30vw"
        unoptimized
        loading={eager ? "eager" : "lazy"}
        onLoad={() => setStatus("loaded")}
        onError={() => setStatus("failed")}
      />
    </span>
  );
}
export function ProductImage(props: Props) {
  return <ImageLoader key={props.src ?? "empty"} {...props} />;
}
