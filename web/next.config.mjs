/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone", // small self-contained server for the Docker image
  poweredByHeader: false,
  async redirects() {
    return [{ source: "/", destination: "/am", permanent: false }]; // Amharic by default
  },
  async headers() {
    return [{
      source: "/:path*",
      headers: [
        { key: "X-Content-Type-Options", value: "nosniff" },
        { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        { key: "X-Frame-Options", value: "DENY" },
      ],
    }];
  },
};
export default nextConfig;
