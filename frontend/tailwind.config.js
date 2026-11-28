// Tailwind CSS 生成配置（离线样式用）
// 重新生成步骤：
//   1. npx -y tailwindcss@3.4.17 -c tailwind.config.js -i tailwind.input.css -o tailwind.gen.css --minify
//   2. 用 tailwind.gen.css 的内容替换 index.html 中的占位符注释 __TAILWIND_CSS__（保留 style 标签）
// 生成后可删除 tailwind.gen.css。样式内联在 index.html 中，打包 exe 无需额外资源文件。
module.exports = {
  content: ["./index.html"], // 在 frontend/ 目录下运行 npx 命令
  theme: {
    extend: {
      colors: {
        brand: {
          50: "#eff6ff",
          100: "#dbeafe",
          500: "#3b82f6",
          600: "#2563eb",
          700: "#1d4ed8",
        },
      },
    },
  },
};
