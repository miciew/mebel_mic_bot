"use client";
import { useState } from "react";
import { ProductImage } from "./ProductImage";
import { Icon } from "@/components/ui/Icon";
export function ProductGallery({
  photos,
  name,
}: {
  photos: string[];
  name: string;
}) {
  const [selected, setSelected] = useState(0);
  const url = photos[selected];
  const video = !!url && /\.(mp4|mov|avi|webm)(?:\?|$)/i.test(url);
  return (
    <div className="product-gallery">
      <div className="gallery-main">
        {video ? (
          <video
            key={url}
            src={url}
            controls
            preload="metadata"
            aria-label={`Видео: ${name}`}
          />
        ) : (
          <ProductImage key={url ?? "empty"} src={url} name={name} eager />
        )}
      </div>
      {photos.length > 1 && (
        <div
          className="gallery-thumbnails"
          role="group"
          aria-label="Фотографии и видео товара"
        >
          {photos.map((photo, index) => (
            <button
              type="button"
              key={`${photo}:${index}`}
              className={index === selected ? "selected" : ""}
              onClick={() => setSelected(index)}
              aria-label={`Медиа ${index + 1}`}
              aria-pressed={index === selected}
            >
              {/\.(mp4|mov|avi|webm)(?:\?|$)/i.test(photo) ? (
                <Icon name="play" />
              ) : (
                <ProductImage src={photo} name={`Фото ${index + 1}`} />
              )}
            </button>
          ))}
        </div>
      )}
      {url && (
        <a
          className="media-original"
          href={url}
          target="_blank"
          rel="noopener noreferrer"
        >
          Открыть оригинал фото или видео <Icon name="arrow" />
        </a>
      )}
    </div>
  );
}
