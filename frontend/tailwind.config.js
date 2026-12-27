/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#15243a",
        muted: "#66758a",
        canvas: "#f5f7fb",
        line: "#e7ebf1",
        brand: "#246b59",
        "brand-dark": "#194f42",
        "brand-soft": "#e9f4f0",
      },
      boxShadow: {
        panel: "0 2px 12px rgba(20, 39, 67, 0.045)",
      },
    },
  },
  plugins: [],
};
