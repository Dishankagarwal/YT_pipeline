import React from "react";
import {
  AbsoluteFill,
  Audio,
  Img,
  Sequence,
  Video,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

type ChartPoint = {label: string; value: number};
type ChartSpec = {
  title?: string;
  chart_type: "bar" | "line" | "scatter";
  unit?: string;
  points: ChartPoint[];
};
type TimedScene = {
  sceneId: number;
  sceneType: "hook" | "broll" | "chart" | "callout";
  visualType: string;
  startFrame: number;
  durationInFrames: number;
  audioStartFrame: number;
  audioDurationInFrames: number;
  audioPath: string;
  assetPath: string | null;
  assetType: "image" | "video" | null;
  onScreenText: string;
  keyTakeaway: string;
  narration: string;
  visualBrief: string;
  chartSpec: ChartSpec | null;
  sourceAttribution: string | null;
  sourceUrl: string | null;
  layout: "left" | "right" | "center";
  zoomDirection: "in" | "out";
  beatIndex?: number;
  cutawayPath?: string | null;
};
type Caption = {startFrame: number; endFrame: number; text: string};
export type RenderManifest = {
  width: number;
  height: number;
  fps: number;
  durationInFrames: number;
  selectedTitle: string;
  audioPath: string;
  captions: Caption[];
  scenes: TimedScene[];
  visualBeats?: TimedScene[];
  backgroundMusicPath: string | null;
};

const COLORS = {
  background: "#080d13",
  panel: "#111b27",
  text: "#f3f6fa",
  muted: "#a9b8c8",
  accent: "#9ce3b0",
  line: "#547061",
};

const assetUrl = (path: string) => staticFile(path.replaceAll("\\", "/"));

const SceneLayer: React.FC<{
  scene: TimedScene;
  sceneIndex: number;
  selectedTitle: string;
}> = ({scene, sceneIndex, selectedTitle}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const fadeFrames = Math.min(12, Math.floor(scene.durationInFrames / 3));
  // The incoming layer dissolves over an opaque outgoing layer.
  const opacity = sceneIndex === 0 ? 1 : Math.min(1, frame / Math.max(1, fadeFrames));
  const beatProgress = Math.min(frame / Math.max(scene.durationInFrames - 1, 1), 1);
  const zoomIn = scene.zoomDirection === "in";
  const zoomRange = 0.08 * Math.min(scene.durationInFrames, fps * 12) / (fps * 12);
  const zoom = zoomIn
    ? 1 + beatProgress * zoomRange
    : 1 + (1 - beatProgress) * zoomRange;
  const drift = (beatProgress - 0.5) * 48 * (zoomIn ? 1 : -1);

  if (scene.cutawayPath) {
    return (
      <AbsoluteFill style={{opacity, overflow: "hidden", background: COLORS.background}}>
        <Img src={assetUrl(scene.cutawayPath)} style={{
          width: "100%", height: "100%", objectFit: "cover",
          transform: `scale(${1 + 0.04 * (zoomIn ? beatProgress : 1 - beatProgress)})`,
        }} />
      </AbsoluteFill>
    );
  }

  return (
    <AbsoluteFill style={{opacity, overflow: "hidden", backgroundColor: COLORS.background}}>
      {scene.assetPath && scene.assetType === "image" ? (
        <Img
          src={assetUrl(scene.assetPath)}
          style={{
            position: "absolute",
            width: "100%",
            height: "100%",
            objectFit: "cover",
            transform: `scale(${zoom}) translateX(${drift}px)`,
            filter: "brightness(0.52) saturate(0.78)",
          }}
        />
      ) : null}
      {scene.assetPath && scene.assetType === "video" ? (
        <Video
          src={assetUrl(scene.assetPath)}
          muted
          loop
          style={{
            position: "absolute",
            width: "100%",
            height: "100%",
            objectFit: "cover",
            transform: `scale(${zoom}) translateX(${drift}px)`,
            filter: "brightness(0.52) saturate(0.78)",
          }}
        />
      ) : null}
      {!scene.assetPath && (scene.sceneType === "broll" || scene.sceneType === "callout") ? (
        <AmbientBackdrop frame={frame} />
      ) : null}
      <AbsoluteFill style={{background: "radial-gradient(ellipse at center, transparent 38%, #020509c9 100%)"}} />
      {scene.sceneType === "hook" && sceneIndex === 0 ? (
        <HookCard scene={scene} selectedTitle={selectedTitle} frame={frame} fps={fps} />
      ) : scene.sceneType === "hook" ? (
        <ChapterCard scene={scene} />
      ) : null}
      {scene.sceneType === "chart" && scene.chartSpec ? (
        <ChartCard scene={scene} chart={scene.chartSpec} frame={frame} fps={fps} />
      ) : null}
      {scene.sceneType === "callout" ? (
        <CalloutCard scene={scene} frame={frame} fps={fps} />
      ) : null}
      {scene.sceneType === "broll" ? (
        <BrollLabel scene={scene} layout={scene.layout} />
      ) : null}
      {scene.sourceAttribution && (scene.sceneType !== "hook" || sceneIndex > 0) ? (
        <div style={attributionStyle}>{scene.sourceAttribution}</div>
      ) : null}
    </AbsoluteFill>
  );
};

const ChapterCard: React.FC<{scene: TimedScene}> = ({scene}) => (
  <AbsoluteFill style={{justifyContent: "center", padding: "100px 180px 190px"}}>
    <div style={{width: 110, height: 6, background: COLORS.accent, marginBottom: 32}} />
    <div style={{...titleStyle, fontSize: 68, maxWidth: 1400, overflowWrap: "anywhere"}}>
      {scene.onScreenText.trim() || scene.keyTakeaway || `Chapter ${scene.sceneId}`}
    </div>
  </AbsoluteFill>
);

const HookCard: React.FC<{
  scene: TimedScene;
  selectedTitle: string;
  frame: number;
  fps: number;
}> = ({scene, selectedTitle, frame, fps}) => {
  const enter = spring({frame, fps, config: {damping: 22, stiffness: 90}});
  const x = interpolate(enter, [0, 1], [-80, 0]);
  const activeStage = Math.floor(frame / (fps * 2.6)) % 3;
  const stages = ["CONTEXT", "DECISION", "IMPACT"];
  return (
    <AbsoluteFill style={{
      justifyContent: "center",
      alignItems: scene.layout === "left" ? "flex-start" : scene.layout === "right" ? "flex-end" : "center",
      padding: "120px 150px",
      textAlign: scene.layout === "right" ? "right" : scene.layout === "center" ? "center" : "left",
    }}>
      <AmbientBackdrop frame={frame} />
      <div style={{
        position: "relative",
        width: 1450,
        maxWidth: "100%",
        transform: `translateX(${x}px)`,
        opacity: enter,
      }}>
        <div style={eyebrowStyle}>A TECHNOLOGY CASE STUDY</div>
        <div style={{...titleStyle, fontSize: 66, marginTop: 26, overflowWrap: "anywhere"}}>
          {selectedTitle}
        </div>
        {scene.onScreenText ? (
          <div style={{...headlineStyle, marginTop: 34}}>{scene.onScreenText}</div>
        ) : null}
        {scene.keyTakeaway ? (
          <div style={{...takeawayStyle, marginTop: 16}}>{scene.keyTakeaway}</div>
        ) : null}
        <div style={{
          display: "flex",
          justifyContent: scene.layout === "right" ? "flex-end" : scene.layout === "center" ? "center" : "flex-start",
          gap: 18,
          marginTop: 48,
        }}>
          {stages.map((stage, index) => {
            const active = index === activeStage;
            return (
              <div key={stage} style={{
                display: "flex",
                alignItems: "center",
                gap: 12,
                padding: "13px 18px",
                border: `1px solid ${active ? "#9ce3b080" : "#ffffff20"}`,
                borderRadius: 24,
                background: active ? "#9ce3b018" : "#080d1370",
                color: active ? COLORS.text : COLORS.muted,
                fontSize: 16,
                fontWeight: 800,
                letterSpacing: "0.12em",
                opacity: active ? 1 : 0.62,
                transform: `translateY(${active ? -3 : 0}px)`,
              }}>
                <span style={{
                  width: 9,
                  height: 9,
                  borderRadius: "50%",
                  backgroundColor: active ? COLORS.accent : "#728091",
                  boxShadow: active ? "0 0 16px #9ce3b0aa" : "none",
                }} />
                {stage}
              </div>
            );
          })}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const AmbientBackdrop: React.FC<{frame: number}> = ({frame}) => {
  const gridX = (frame * 0.18) % 68;
  const gridY = (frame * 0.1) % 68;
  const glowX = 52 + Math.sin(frame / 90) * 9;
  const glowY = 44 + Math.cos(frame / 115) * 8;
  return (
    <>
      <AbsoluteFill style={{
        opacity: 0.42,
        backgroundImage:
          "linear-gradient(#c0d0e020 1px, transparent 1px), linear-gradient(90deg, #c0d0e020 1px, transparent 1px)",
        backgroundSize: "68px 68px",
        transform: `translate(${gridX}px, ${gridY}px)`,
      }} />
      <AbsoluteFill style={{
        background: `radial-gradient(ellipse at ${glowX}% ${glowY}%, #62bf8644 0%, transparent 43%)`,
      }} />
    </>
  );
};

const BrollLabel: React.FC<{scene: TimedScene; layout: TimedScene["layout"]}> = ({
  scene,
  layout,
}) => (
  <AbsoluteFill style={{
    justifyContent: "flex-end",
    alignItems: layout === "left" ? "flex-start" : layout === "right" ? "flex-end" : "center",
    padding: "0 150px 150px",
  }}>
    <div style={{
      maxWidth: 1050,
      textAlign: layout === "center" ? "center" : layout === "right" ? "right" : "left",
    }}>
      <div style={eyebrowStyle}>FIELD NOTE · {String(scene.sceneId).padStart(2, "0")}</div>
      {scene.onScreenText ? (
        <div style={{...headlineStyle, fontSize: 64, marginTop: 14}}>{scene.onScreenText}</div>
      ) : null}
      {scene.keyTakeaway ? (
        <div style={{...takeawayStyle, marginTop: 14}}>{scene.keyTakeaway}</div>
      ) : null}
    </div>
  </AbsoluteFill>
);

const CalloutCard: React.FC<{scene: TimedScene; frame: number; fps: number}> = ({
  scene,
  frame,
  fps,
}) => {
  const scale = spring({frame, fps, config: {damping: 18, stiffness: 100}});
  return (
    <AbsoluteFill style={{
      justifyContent: "center",
      alignItems: scene.layout === "left" ? "flex-start" : scene.layout === "right" ? "flex-end" : "center",
      padding: 140,
    }}>
      <div style={{
        width: 1420,
        maxWidth: "100%",
        padding: "75px 90px",
        border: "1px solid #c3dfca42",
        borderRadius: 28,
        background: "linear-gradient(135deg, #12201ddd, #101722e8)",
        boxShadow: "0 30px 100px #0008",
        transform: `scale(${interpolate(scale, [0, 1], [0.94, 1])})`,
        textAlign: scene.layout === "center" ? "center" : scene.layout === "right" ? "right" : "left",
      }}>
        <div style={eyebrowStyle}>THE TAKEAWAY</div>
        {scene.onScreenText ? (
          <div style={{...headlineStyle, fontSize: 70, marginTop: 25}}>{scene.onScreenText}</div>
        ) : null}
        {scene.keyTakeaway ? (
          <div style={{...takeawayStyle, fontSize: 34, marginTop: 24}}>{scene.keyTakeaway}</div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};

const ChartCard: React.FC<{
  scene: TimedScene;
  chart: ChartSpec;
  frame: number;
  fps: number;
}> = ({scene, chart, frame, fps}) => {
  const points = chart.points.filter((point) => Number.isFinite(point.value));
  if (points.length === 0) return <CalloutCard scene={scene} frame={frame} fps={fps} />;
  const max = Math.max(...points.map((point) => point.value), 0);
  const min = Math.min(...points.map((point) => point.value), 0);
  const span = Math.max(max - min, 1);
  const plotLeft = 180;
  const plotWidth = 1400;
  const xGap = points.length > 1 ? plotWidth / (points.length - 1) : 0;
  const barWidth = Math.min(84, (xGap || plotWidth) * 0.62);
  const axisFontSize = points.length >= 10 ? 16 : 22;
  const axisLabelMaxChars = Math.max(
    9,
    Math.floor((Math.min(xGap || plotWidth, 250) - 12) / (axisFontSize * 0.5)),
  );
  const baseline = 710;
  const chartHeight = 390;
  const coords = points.map((point, index) => ({
    x: points.length === 1 ? 880 : plotLeft + index * xGap,
    y: baseline - ((point.value - min) / span) * chartHeight,
    value: point.value,
  }));
  const path = coords.map((point, index) =>
    `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`,
  ).join(" ");
  const lineLength = coords.reduce((total, point, index) => {
    if (index === 0) return total;
    const previous = coords[index - 1];
    return total + Math.hypot(point.x - previous.x, point.y - previous.y);
  }, 0);
  const revealFrames = Math.round(fps * 2.8);
  const activePoint = (Math.floor(frame / (fps * 2.5)) + (scene.beatIndex ?? 0)) % points.length;
  const drawProgress = interpolate(frame, [0, revealFrames], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  return (
    <AbsoluteFill style={{justifyContent: "center", padding: "80px 150px 110px"}}>
      <div style={eyebrowStyle}>DATA, IN CONTEXT</div>
      <div style={{...headlineStyle, margin: "15px 0 0", fontSize: 56}}>
        {scene.onScreenText || chart.title || "Reported performance"}
      </div>
      {scene.keyTakeaway && scene.keyTakeaway !== scene.onScreenText ? (
        <div style={{...takeawayStyle, marginTop: 10}}>{scene.keyTakeaway}</div>
      ) : null}
      <svg viewBox="0 0 1760 820" style={{width: "100%", height: 690, marginTop: 5}}>
        <line x1="120" y1={baseline} x2="1650" y2={baseline} stroke="#ffffff35" strokeWidth="2" />
        {chart.chart_type === "bar" ? coords.map((point, index) => {
          const growth = spring({
            frame: frame - index * 14,
            fps,
            config: {damping: 20, stiffness: 75},
            durationInFrames: Math.round(fps * 2.8),
          });
          const barHeight = (baseline - point.y) * growth;
          const active = index === activePoint;
          return (
            <g key={index} opacity={active ? 1 : 0.78}>
              <rect
                x={point.x - barWidth / 2}
                y={baseline - barHeight}
                width={barWidth}
                height={Math.max(1, barHeight)}
                rx="12"
                fill={active ? "#c8f5d4" : index % 2 ? "#79c99a" : "#b2edc3"}
                style={{filter: active ? "drop-shadow(0 0 16px #9ce3b077)" : "none"}}
              />
              <text
                x={point.x}
                y={baseline - barHeight - 22}
                textAnchor="middle"
                style={{...valueStyle, fill: active ? "#d5ffe0" : valueStyle.fill}}
              >
                {formatValue(point.value, chart.unit)}
              </text>
              <text
                x={point.x}
                y={baseline + 45}
                textAnchor="middle"
                style={{...axisStyle, fontSize: axisFontSize}}
              >
                {wrapAxisLabel(points[index].label, axisLabelMaxChars).map((line, lineIndex) => (
                  <tspan
                    key={`${index}-${lineIndex}`}
                    x={point.x}
                    dy={lineIndex === 0 ? 0 : axisFontSize + 2}
                  >
                    {line}
                  </tspan>
                ))}
              </text>
            </g>
          );
        }) : (
          <>
            <path
              d={path}
              fill="none"
              stroke="#9ce3b0"
              strokeWidth="8"
              strokeLinecap="round"
              strokeLinejoin="round"
              strokeDasharray={lineLength}
              strokeDashoffset={lineLength * (1 - drawProgress)}
            />
            {coords.map((point, index) => {
              const pop = spring({frame: frame - index * 4, fps, config: {damping: 16}});
              const active = index === activePoint;
              return (
                <g key={index} opacity={pop}>
                  <circle
                    cx={point.x}
                    cy={point.y}
                    r={active ? 16 : 11}
                    fill={active ? "#d5ffe0" : "#9ce3b0"}
                    style={{filter: active ? "drop-shadow(0 0 16px #9ce3b077)" : "none"}}
                  />
                  <text
                    x={point.x}
                    y={point.y - 28}
                    textAnchor="middle"
                    style={{...valueStyle, fill: active ? "#d5ffe0" : valueStyle.fill}}
                  >
                    {formatValue(point.value, chart.unit)}
                  </text>
                  <text
                    x={point.x}
                    y={baseline + 45}
                    textAnchor="middle"
                    style={{...axisStyle, fontSize: axisFontSize}}
                  >
                    {wrapAxisLabel(points[index].label, axisLabelMaxChars).map((line, lineIndex) => (
                      <tspan
                        key={`${index}-${lineIndex}`}
                        x={point.x}
                        dy={lineIndex === 0 ? 0 : axisFontSize + 2}
                      >
                        {line}
                      </tspan>
                    ))}
                  </text>
                </g>
              );
            })}
          </>
        )}
      </svg>
    </AbsoluteFill>
  );
};

const formatValue = (value: number, unit?: string) => {
  const formatted = value.toLocaleString(undefined, {maximumFractionDigits: 1});
  const normalizedUnit = unit?.trim() ?? "";
  const lowerUnit = normalizedUnit.toLowerCase();
  if (lowerUnit === "%" || lowerUnit === "percent") return `${formatted}%`;
  if (/^\$[bmk]$/i.test(normalizedUnit)) {
    return `$${formatted}${normalizedUnit.slice(1).toUpperCase()}`;
  }
  if (lowerUnit === "usd billions" || lowerUnit === "usd billion") {
    return `$${formatted}B`;
  }
  if (normalizedUnit === "$") return `$${formatted}`;
  if (/^[bmk]$/i.test(normalizedUnit)) {
    return `${formatted}${normalizedUnit.toUpperCase()}`;
  }
  if (lowerUnit === "x") return `${formatted}x`;
  return normalizedUnit ? `${formatted} ${normalizedUnit}` : formatted;
};

const wrapAxisLabel = (label: string, maxChars: number) => {
  const words = label.trim().split(/\s+/).filter(Boolean);
  const lines: string[] = [];
  for (const word of words) {
    if (word.length > maxChars) {
      if (lines.length < 2) {
        lines.push(`${word.slice(0, maxChars - 1)}…`);
      } else {
        lines[1] = `${lines[1].slice(0, maxChars - 1).trimEnd()}…`;
      }
      break;
    }
    const currentLine = lines[lines.length - 1];
    if (!currentLine || `${currentLine} ${word}`.length <= maxChars) {
      if (currentLine) lines[lines.length - 1] = `${currentLine} ${word}`;
      else lines.push(word);
    } else if (lines.length < 2) {
      lines.push(word);
    } else {
      const lastLine = lines[1];
      lines[1] = `${lastLine.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`;
      break;
    }
  }
  return lines;
};

const CaptionBar: React.FC<{captions: Caption[]}> = ({captions}) => {
  const frame = useCurrentFrame();
  const caption = captions.find((item) => frame >= item.startFrame && frame < item.endFrame);
  if (!caption) return null;
  return (
    <AbsoluteFill style={{justifyContent: "flex-end", alignItems: "center", padding: "0 180px 42px", pointerEvents: "none"}}>
      <div style={{
        maxWidth: 1500,
        padding: "14px 28px",
        borderRadius: 10,
        background: "#080b10d9",
        color: "#fff",
        fontFamily: "Arial, sans-serif",
        fontSize: 29,
        fontWeight: 600,
        lineHeight: 1.25,
        textAlign: "center",
        textShadow: "0 2px 6px #000",
      }}>{caption.text}</div>
    </AbsoluteFill>
  );
};

export const DocumentaryVideo: React.FC<RenderManifest> = (props) => {
  const frame = useCurrentFrame();
  const visualScenes = props.visualBeats ?? props.scenes;
  const activeNarration = props.scenes.some(
    (scene) => frame >= scene.audioStartFrame && frame < scene.audioStartFrame + scene.audioDurationInFrames,
  );
  return (
    <AbsoluteFill style={{backgroundColor: COLORS.background, color: COLORS.text, fontFamily: "Arial, Inter, sans-serif"}}>
      {visualScenes.map((scene, sceneIndex) => (
        <Sequence
          key={`visual-${scene.sceneId}-${scene.beatIndex ?? 0}`}
          from={scene.startFrame}
          durationInFrames={scene.durationInFrames}
          layout="none"
        >
          <SceneLayer scene={scene} sceneIndex={sceneIndex} selectedTitle={props.selectedTitle} />
        </Sequence>
      ))}
      {props.scenes.map((scene) => (
        <Sequence
          key={`audio-${scene.sceneId}`}
          from={scene.audioStartFrame}
          durationInFrames={scene.audioDurationInFrames}
          layout="none"
        >
          <Audio src={assetUrl(scene.audioPath)} />
        </Sequence>
      ))}
      {props.backgroundMusicPath ? (
        <Audio
          src={assetUrl(props.backgroundMusicPath)}
          loop
          volume={activeNarration ? 0.065 : 0.14}
        />
      ) : null}
      <CaptionBar captions={props.captions} />
    </AbsoluteFill>
  );
};

const eyebrowStyle: React.CSSProperties = {
  color: COLORS.accent,
  fontSize: 20,
  fontWeight: 800,
  letterSpacing: "0.18em",
};
const titleStyle: React.CSSProperties = {
  color: COLORS.text,
  fontSize: 82,
  fontWeight: 800,
  lineHeight: 1.08,
  letterSpacing: "-0.045em",
};
const headlineStyle: React.CSSProperties = {
  color: COLORS.text,
  fontSize: 72,
  fontWeight: 750,
  lineHeight: 1.08,
  letterSpacing: "-0.035em",
};
const takeawayStyle: React.CSSProperties = {
  color: COLORS.muted,
  fontSize: 31,
  lineHeight: 1.4,
};
const attributionStyle: React.CSSProperties = {
  position: "absolute",
  top: 36,
  right: 56,
  maxWidth: 700,
  padding: "10px 16px",
  border: "1px solid #ffffff20",
  borderRadius: 24,
  background: "#091018c9",
  color: "#d2ddd8",
  fontSize: 16,
  textAlign: "right",
};
const valueStyle: React.CSSProperties = {
  fill: "#f5f8fc",
  fontSize: 27,
  fontWeight: 800,
};
const axisStyle: React.CSSProperties = {
  fill: "#c5d0dc",
  fontSize: 22,
  fontWeight: 600,
};
