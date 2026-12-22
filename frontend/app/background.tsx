"use client";

import { useEffect, useRef, useState } from "react";
import { PALETTES, usePreferences } from "./i18n";

/** Animated or still background. Custom image is kept only on this device. */
export default function Background() {
  const { palettePref, bgPref, themePref } = usePreferences();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [image, setImage] = useState<string | null>(null);
  const [darkness, setDarkness] = useState(0.72);

  useEffect(() => {
    setImage(localStorage.getItem("bg_image"));
    const saved = Number(localStorage.getItem("bg_darkness"));
    if (saved >= 0.4 && saved <= 0.9) setDarkness(saved);
    const onStorage = () => {
      setImage(localStorage.getItem("bg_image"));
      const value = Number(localStorage.getItem("bg_darkness"));
      if (value >= 0.4 && value <= 0.9) setDarkness(value);
    };
    window.addEventListener("bg-image-changed", onStorage);
    return () => window.removeEventListener("bg-image-changed", onStorage);
  }, [bgPref]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || bgPref === "image") return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const palette = PALETTES[palettePref];
    const dark = document.documentElement.dataset.theme !== "light";
    let raf = 0;
    let frame = 0;
    const resize = () => {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
    };
    resize();
    window.addEventListener("resize", resize);
    const bars = Array.from({ length: 48 }, (_, i) => (i * 37) % 100);
    const glyphs = Array.from({ length: 70 }, (_, i) => ({
      x: (i * 53) % 100,
      y: (i * 29) % 100,
      s: 0.4 + ((i * 7) % 10) / 12,
      c: "{}[]();<>/=+-*".charAt(i % 13),
    }));
    const draw = () => {
      frame += 1;
      const { width, height } = canvas;
      ctx.fillStyle = dark ? palette.bg : palette.bgLight;
      ctx.fillRect(0, 0, width, height);
      ctx.globalAlpha = dark ? 0.38 : 0.3;
      if (bgPref === "sort") {
        const bw = width / bars.length;
        bars.forEach((value, i) => {
          const h = ((value + Math.sin(frame / 28 + i) * 14 + 100) % 100) / 100 * height;
          ctx.fillStyle = i % 9 === 0 ? palette.pink : palette.hair;
          ctx.fillRect(i * bw + 1, height - h, bw - 2, h);
        });
      } else if (bgPref === "brackets") {
        ctx.font = "18px monospace";
        glyphs.forEach((g, i) => {
          ctx.fillStyle = i % 8 === 0 ? palette.pink : palette.hair;
          const y = ((g.y + frame * g.s * 0.12) % 105) / 100 * height;
          ctx.fillText(g.c, (g.x / 100) * width, y);
        });
      } else if (bgPref !== "plain") {
        ctx.strokeStyle = palette.hair;
        ctx.fillStyle = palette.hair;
        if (bgPref === "grid") {
          for (let x = 0; x < width; x += 28) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke(); }
          for (let y = 0; y < height; y += 28) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke(); }
        } else if (bgPref === "dots") {
          for (let x = 14; x < width; x += 28) for (let y = 14; y < height; y += 28) { ctx.beginPath(); ctx.arc(x, y, 2, 0, 7); ctx.fill(); }
        } else if (bgPref === "ichimatsu") {
          for (let x = 0; x < width; x += 56) for (let y = 0; y < height; y += 56) {
            if (((x + y) / 56) % 2 === 0) ctx.fillRect(x, y, 56, 56);
          }
        } else if (bgPref === "seigaiha") {
          for (let y = 0; y < height + 40; y += 28) for (let x = -40; x < width + 40; x += 56) {
            for (const r of [28, 20, 12]) { ctx.beginPath(); ctx.arc(x + ((y / 28) % 2) * 28, y, r, Math.PI, 0); ctx.stroke(); }
          }
        }
      }
      ctx.globalAlpha = 1;
      if (bgPref === "sort" || bgPref === "brackets") raf = requestAnimationFrame(draw);
    };
    draw();
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", resize);
    };
  }, [palettePref, bgPref, themePref]);

  if (bgPref === "image" && image) {
    return (
      <div
        className="bg-image"
        aria-hidden="true"
        style={{ backgroundImage: `url(${image})`, ["--bg-darkness" as string]: darkness }}
      />
    );
  }
  return <canvas ref={canvasRef} className="bg-canvas" aria-hidden="true" />;
}
