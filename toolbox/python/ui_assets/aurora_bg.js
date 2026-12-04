/* ConvenientBox GPU 实时域扭曲丝绸流光背景（WebGL2 Fragment Shader + Canvas 2D 回退） */
(() => {
  "use strict";

  const VERT_SRC = `#version 300 es
  const vec2 POS[3] = vec2[](
    vec2(-1.0, -1.0),
    vec2( 3.0, -1.0),
    vec2(-1.0,  3.0)
  );
  void main() {
    gl_Position = vec4(POS[gl_VertexID], 0.0, 1.0);
  }`;

  const FRAG_SRC = `#version 300 es
  precision highp float;

  uniform vec2 u_resolution;
  uniform float u_time;
  uniform vec2 u_mouse;

  out vec4 outColor;

  float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
  }

  float noise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    float a = hash21(i);
    float b = hash21(i + vec2(1.0, 0.0));
    float c = hash21(i + vec2(0.0, 1.0));
    float d = hash21(i + vec2(1.0, 1.0));
    return mix(mix(a, b, u.x), mix(c, d, u.x), u.y);
  }

  float fbm(vec2 p) {
    float v = 0.0;
    float a = 0.5;
    mat2 rot = mat2(0.80, -0.60, 0.60, 0.80);
    for (int i = 0; i < 4; i++) {
      v += a * noise(p);
      p = rot * p * 2.02;
      a *= 0.5;
    }
    return v;
  }

  float interleavedGradientNoise(vec2 xy) {
    return fract(52.9829189 * fract(dot(xy, vec2(0.06711056, 0.00583715))));
  }

  void main() {
    vec2 uv = gl_FragCoord.xy / u_resolution;
    float minDim = min(u_resolution.x, u_resolution.y);
    vec2 p = (gl_FragCoord.xy - 0.5 * u_resolution) / minDim;

    // 轻微斜向倾斜坐标，让丝绸流光带自然贯穿左下侧栏至右中景深
    mat2 tilt = mat2(0.927, -0.375, 0.375, 0.927);
    vec2 pt = tilt * p;

    float t = u_time * 0.44;
    vec2 mousePull = (u_mouse - 0.5) * 0.34;

    // 两级 FBM 域扭曲构建连绵折叠的流体纹理
    vec2 q = vec2(
      fbm(pt * 1.15 + vec2(t * 0.65, -t * 0.42)),
      fbm(pt * 1.15 + vec2(5.2 - t * 0.50, 1.3 + t * 0.56))
    );

    vec2 r = vec2(
      fbm(pt * 1.65 + 2.25 * q + mousePull + vec2(1.7 + t * 0.52, 9.2 - t * 0.35)),
      fbm(pt * 1.65 + 2.25 * q - mousePull * 0.6 + vec2(8.3 - t * 0.38, 2.8 + t * 0.48))
    );

    float warpField = fbm(pt * 1.22 + 1.90 * r);

    // 柔和丝绸主光带 + 锐利焦散脊线干涉
    float ribbonWave = sin(pt.y * 2.90 + pt.x * 1.15 + warpField * 5.2 + t * 1.45);
    float silk = smoothstep(-0.55, 0.90, ribbonWave) * smoothstep(0.16, 0.94, warpField);

    float causticArg = (pt.y * 2.55 - pt.x * 0.85) + warpField * 5.6 - t * 1.15;
    float ridge = pow(max(0.0, 1.0 - abs(sin(causticArg))), 5.0) * smoothstep(0.22, 0.85, q.x);

    // 构图亮度控制：侧栏与半透明液态玻璃背面呈现通透清晰的丝绸纹理，同时维持文字高对比可读
    float sidebarLift = 1.0 + 0.34 * (1.0 - smoothstep(0.06, 0.34, uv.x));
    float centerCalm = 1.0 - 0.04 * smoothstep(0.24, 0.72, uv.x) * (1.0 - abs(uv.y - 0.5));
    float vignette = 1.0 - 0.16 * dot(uv - 0.5, uv - 0.5);

    vec3 baseAbyss = vec3(0.025, 0.036, 0.062);
    vec3 deepIndigo = vec3(0.068, 0.145, 0.315);
    vec3 cobaltSilk = vec3(0.175, 0.445, 0.860);
    vec3 arcticTeal = vec3(0.125, 0.695, 0.765);
    vec3 silverCrest = vec3(0.700, 0.880, 1.000);

    vec3 col = baseAbyss;
    col = mix(col, deepIndigo, smoothstep(0.10, 0.86, warpField) * 0.88);
    col += cobaltSilk * silk * 0.56 * sidebarLift;
    col += arcticTeal * smoothstep(0.24, 0.90, r.y) * silk * 0.44;
    col += silverCrest * ridge * 0.34 * sidebarLift;

    col *= vignette * centerCalm;
    col = clamp(col, 0.0, 1.0);

    // Interleaved Gradient Noise 抖动消除 8-bit 暗部色带条纹
    float dither = (interleavedGradientNoise(gl_FragCoord.xy) - 0.5) * (1.5 / 255.0);
    col = clamp(col + dither, 0.0, 1.0);

    outColor = vec4(col, 1.0);
  }`;

  function compileShader(gl, type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
      const info = gl.getShaderInfoLog(sh) || "Shader compile error";
      gl.deleteShader(sh);
      throw new Error(info);
    }
    return sh;
  }

  function createProgram(gl, vsSrc, fsSrc) {
    const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
    const fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      const info = gl.getProgramInfoLog(prog) || "Program link error";
      gl.deleteProgram(prog);
      throw new Error(info);
    }
    return prog;
  }

  function initWebGL2(canvas) {
    const gl = canvas.getContext("webgl2", {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: "low-power",
      preserveDrawingBuffer: true,
    });
    if (!gl) return null;

    let prog;
    try {
      prog = createProgram(gl, VERT_SRC, FRAG_SRC);
    } catch (_err) {
      return null;
    }

    const vao = gl.createVertexArray();
    const uRes = gl.getUniformLocation(prog, "u_resolution");
    const uTime = gl.getUniformLocation(prog, "u_time");
    const uMouse = gl.getUniformLocation(prog, "u_mouse");

    return {
      mode: "webgl2",
      resize() {
        const dpr = Math.min(window.devicePixelRatio || 1, 1.5) * 0.55;
        const w = Math.max(160, Math.round(window.innerWidth * dpr));
        const h = Math.max(120, Math.round(window.innerHeight * dpr));
        if (canvas.width !== w || canvas.height !== h) {
          canvas.width = w;
          canvas.height = h;
        }
        gl.viewport(0, 0, canvas.width, canvas.height);
      },
      render(timeSec, mx, my) {
        gl.useProgram(prog);
        gl.bindVertexArray(vao);
        gl.uniform2f(uRes, canvas.width, canvas.height);
        gl.uniform1f(uTime, timeSec);
        gl.uniform2f(uMouse, mx, 1.0 - my);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
      },
    };
  }

  function initCanvas2DFallback(canvas) {
    const ctx = canvas.getContext("2d");
    return {
      mode: "canvas2d",
      resize() {
        const dpr = Math.min(window.devicePixelRatio || 1, 1.5) * 0.5;
        canvas.width = Math.max(160, Math.round(window.innerWidth * dpr));
        canvas.height = Math.max(120, Math.round(window.innerHeight * dpr));
      },
      render(timeSec, mx, my) {
        const w = canvas.width;
        const h = canvas.height;
        ctx.fillStyle = "#06080D";
        ctx.fillRect(0, 0, w, h);

        const waves = [
          { baseY: 0.28, amp: 0.16, freq: 2.3, speed: 0.35, color: "rgba(37, 99, 235, 0.22)", width: h * 0.38 },
          { baseY: 0.54, amp: 0.14, freq: 1.9, speed: -0.28, color: "rgba(20, 184, 166, 0.14)", width: h * 0.32 },
          { baseY: 0.72, amp: 0.12, freq: 2.7, speed: 0.24, color: "rgba(125, 211, 252, 0.12)", width: h * 0.22 },
        ];
        waves.forEach((wv) => {
          ctx.beginPath();
          const pullY = (my - 0.5) * h * 0.08;
          for (let x = 0; x <= w; x += Math.max(8, Math.floor(w / 32))) {
            const nx = x / w;
            const y =
              h * wv.baseY +
              pullY +
              Math.sin(nx * wv.freq * Math.PI + timeSec * wv.speed + (mx - 0.5)) * h * wv.amp;
            if (x === 0) ctx.moveTo(x, y);
            else ctx.lineTo(x, y);
          }
          ctx.strokeStyle = wv.color;
          ctx.lineWidth = wv.width;
          ctx.lineCap = "round";
          ctx.stroke();
        });
      },
    };
  }

  document.addEventListener("DOMContentLoaded", () => {
    const canvas = document.getElementById("aurora-canvas");
    if (!canvas) return;

    const renderer = initWebGL2(canvas) || initCanvas2DFallback(canvas);
    renderer.resize();

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let rafId = null;
    let startTs = performance.now();
    let manualTime = null;
    let targetMx = 0.35;
    let targetMy = 0.45;
    let curMx = targetMx;
    let curMy = targetMy;

    window.addEventListener("resize", () => {
      renderer.resize();
      if (reducedMotion || manualTime !== null) {
        renderer.render(manualTime !== null ? manualTime : 2.5, curMx, curMy);
      }
    });

    window.addEventListener(
      "pointermove",
      (e) => {
        if (window.innerWidth > 0 && window.innerHeight > 0) {
          targetMx = e.clientX / window.innerWidth;
          targetMy = e.clientY / window.innerHeight;
        }
      },
      { passive: true }
    );

    function frame(now) {
      curMx += (targetMx - curMx) * 0.06;
      curMy += (targetMy - curMy) * 0.06;
      const t = manualTime !== null ? manualTime : (now - startTs) / 1000.0;
      renderer.render(t, curMx, curMy);
      if (!reducedMotion && !document.hidden) {
        rafId = requestAnimationFrame(frame);
      } else {
        rafId = null;
      }
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden && rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      } else if (!document.hidden && !reducedMotion && rafId === null) {
        rafId = requestAnimationFrame(frame);
      }
    });

    window.__CBOX_AURORA__ = {
      mode: renderer.mode,
      setTime: (sec) => {
        manualTime = sec === null ? null : Number(sec);
        renderer.render(manualTime !== null ? manualTime : (performance.now() - startTs) / 1000.0, curMx, curMy);
      },
    };

    if (reducedMotion) {
      renderer.render(2.5, curMx, curMy);
    } else {
      rafId = requestAnimationFrame(frame);
    }
  });
})();
