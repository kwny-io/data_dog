// Original geometry, kinematics and license are packed from the project's Go2 MJCF.
import type { Sample } from "./telemetry-replay";
type Bone = {
  name: string;
  parent: string;
  pos: number[];
  geoms: { key: string; color: string; p: number[]; q: number[] }[];
};
type Rig = {
  meshes: Record<string, [number, number, number]>;
  bones: Bone[];
  license: string;
};
type Matrix = number[];
const leg: Record<string, string> = {
  FR: "front_right",
  FL: "front_left",
  RR: "rear_right",
  RL: "rear_left",
};
const colors: Record<string, number[]> = {
  metal: [0.72, 0.78, 0.86],
  gray: [0.55, 0.64, 0.75],
  black: [0.1, 0.135, 0.19],
  white: [0.94, 0.96, 1],
};
function mul(a: Matrix, b: Matrix) {
  return Array.from({ length: 16 }, (_, i) => {
    let v = 0;
    for (let j = 0; j < 4; j++) v += a[(i & 3) + j * 4]! * b[(i & 12) + j]!;
    return v;
  });
}
function affine(
  [w = 1, x = 0, y = 0, z = 0]: number[],
  [a = 0, b = 0, c = 0]: number[] = [],
) {
  return [
    1 - 2 * y * y - 2 * z * z,
    2 * (x * y + w * z),
    2 * (x * z - w * y),
    0,
    2 * (x * y - w * z),
    1 - 2 * x * x - 2 * z * z,
    2 * (y * z + w * x),
    0,
    2 * (x * z + w * y),
    2 * (y * z - w * x),
    1 - 2 * x * x - 2 * y * y,
    0,
    a,
    b,
    c,
    1,
  ];
}
function rot(axis: number, angle: number, pos?: number[]) {
  const q = [Math.cos(angle / 2), 0, 0, 0];
  q[axis] = Math.sin(angle / 2);
  return affine(q, pos);
}
export type Channel = "temperature" | "current" | "torque";
export type Pose = {
  points: Sample[];
  yaw: number;
  elevation: number;
  selected: string;
  channel: Channel;
  limit?: number;
};
export type Pin = { key: string; x: number; y: number; value?: number };

async function data() {
  const inline = document.getElementById("go2-model")?.textContent;
  if (inline) return Uint8Array.from(atob(inline), (c) => c.charCodeAt(0)).buffer;
  const res = await fetch("/go2.bin");
  if (!res.ok) throw Error("模型读取失败");
  return res.arrayBuffer();
}
let binary: Promise<ArrayBuffer> | undefined;
export async function renderer(canvas: HTMLCanvasElement) {
  if (typeof WebGL2RenderingContext === "undefined")
    throw Error("浏览器未启用 WebGL 2");
  const gl = canvas.getContext("webgl2", { antialias: true, alpha: true });
  if (!gl) throw Error("浏览器未启用 WebGL 2");
  const bytes = await (binary ??= data());
  const n = new DataView(bytes).getUint32(0, true);
  const rig = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, 4, n))) as Rig;
  const program = gl.createProgram()!;
  function shader(type: number, source: string) {
    const s = gl!.createShader(type)!;
    gl!.shaderSource(s, source);
    gl!.compileShader(s);
    if (!gl!.getShaderParameter(s, gl!.COMPILE_STATUS)) throw Error("渲染器编译失败");
    gl!.attachShader(program, s);
    gl!.deleteShader(s);
  }
  shader(
    gl.VERTEX_SHADER,
    `#version 300 es
  layout(location=0) in vec3 v;
  layout(location=1) in vec3 normal;
  uniform mat4 m;
  out vec3 N;
  void main(){
    vec3 p=(m*vec4(v*.00001,1.)).xyz;
    gl_Position=vec4(p.x*2.12,(p.z+.114)*3.15,p.y,1.);
    N=mat3(m)*normal;
  }`,
  );
  shader(
    gl.FRAGMENT_SHADER,
    `#version 300 es
  precision highp float;
  in vec3 N;
  uniform vec3 color;
  out vec4 frag;
  void main(){
    vec3 n=normalize(N);
    float d=max(0.,dot(n,normalize(vec3(-.4,-.55,.9))));
    float edge=pow(1.-abs(n.y),3.);
    frag=vec4(color*(.48+.65*d)+vec3(.17,.27,.35)*edge+vec3(.23)*pow(d,28.),1.);
  }`,
  );
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error("无法显示三维模型");
  const vertex = gl.createBuffer(),
    indices = gl.createBuffer();
  const buffer = new Uint8Array(bytes, 4 + n);
  gl.bindBuffer(gl.ARRAY_BUFFER, vertex);
  gl.bufferData(gl.ARRAY_BUFFER, buffer, gl.STATIC_DRAW);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, buffer, gl.STATIC_DRAW);
  const transform = gl.getUniformLocation(program, "m"),
    color = gl.getUniformLocation(program, "color");
  gl.enableVertexAttribArray(0);
  gl.enableVertexAttribArray(1);
  gl.enable(gl.DEPTH_TEST);
  gl.useProgram(program);
  function draw(p: Pose) {
    const g = gl!;
    g.viewport(0, 0, canvas.width, canvas.height);
    g.clear(g.COLOR_BUFFER_BIT | g.DEPTH_BUFFER_BIT);
    const pin: Pin[] = [];
    const frames: Record<string, Matrix> = {};
    const sensors = new Map(p.points.map((s) => [s.part, s]));
    const imu = p.points.filter(
      (s) => s.roll != null || s.pitch != null || s.yaw != null,
    ).sort((a, b) => b.time - a.time)[0];
    const view = mul(rot(1, p.elevation), rot(3, p.yaw));
    const body = mul(
      view,
      mul(rot(3, imu?.yaw ?? 0), mul(rot(2, imu?.pitch ?? 0), rot(1, imu?.roll ?? 0))),
    );
    for (const bone of rig.bones) {
      const [side = "", axis = ""] = bone.name.split("_");
      const prefix = "joint_motor." + leg[side] + "_";
      const hasCalf = sensors.has(prefix + "calf");
      const alias = (axis === "calf" && !hasCalf) ||
        (axis === "thigh" && hasCalf && !sensors.has(prefix + "thigh"));
      const key = prefix + (alias ? "knee" : axis);
      const sensor = sensors.get(key);
      const value = p.channel === "temperature" ? sensor?.value : sensor?.[p.channel];
      const neutral = axis === "hip" ? 0 : axis === "thigh" ? 0.9 : -1.8;
      const mat = bone.parent
        ? mul(
            frames[bone.parent]!,
            rot(axis === "hip" ? 1 : 2, sensor?.q ?? neutral, bone.pos),
          )
        : body;
      frames[bone.name] = mat;
      if (sensor)
        pin.push({
          key,
          x: 50 + 106 * mat[12]!,
          y: 50 - 157.5 * (mat[14]! + 0.114),
          value,
        });
      for (const geom of bone.geoms) {
        const [start, element, count] = rig.meshes[geom.key]!;
        const ratio = value != null && p.limit ? Math.abs(value) / p.limit : 0;
        const rgb =
          ratio >= 1
            ? [1, 0.18, 0.19]
            : ratio >= 0.9
              ? [1, 0.57, 0.1]
              : p.selected === key
                ? [0.12, 0.78, 0.79]
                : colors[geom.color]!;
        g.uniform3fv(color, rgb);
        g.uniformMatrix4fv(transform, false, mul(mat, affine(geom.q, geom.p)));
        g.vertexAttribPointer(0, 3, g.SHORT, false, 12, start);
        g.vertexAttribPointer(1, 3, g.SHORT, true, 12, start + 6);
        g.drawElements(g.TRIANGLES, count, g.UNSIGNED_INT, element);
      }
    }
    return pin;
  }
  return {
    draw,
    dispose() {
      gl.deleteBuffer(vertex);
      gl.deleteBuffer(indices);
      gl.deleteProgram(program);
    },
  };
}
