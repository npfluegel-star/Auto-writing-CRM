/** @type {import('next').NextConfig} */
const nextConfig = {
  // The FastAPI base URL the UI reads the core layer from.
  env: {
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000",
  },
};

export default nextConfig;
