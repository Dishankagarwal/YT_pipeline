import React from "react";
import { Composition } from "remotion";
import { DocumentaryVideo, type RenderManifest } from "./DocumentaryVideo";

const defaultManifest: RenderManifest = {
  width: 1920,
  height: 1080,
  fps: 30,
  durationInFrames: 300,
  selectedTitle: "Technology, Explained",
  audioPath: "",
  captions: [],
  scenes: [
    {
      sceneId: 1,
      sceneType: "hook",
      visualType: "callout_card",
      startFrame: 0,
      durationInFrames: 300,
      audioStartFrame: 0,
      audioDurationInFrames: 300,
      audioPath: "",
      assetPath: null,
      assetType: null,
      onScreenText: "One decision changed everything",
      keyTakeaway: "A clear choice reshaped the company.",
      narration: "",
      visualBrief: "",
      chartSpec: null,
      sourceAttribution: null,
      sourceUrl: null,
      layout: "left",
      zoomDirection: "in",
    },
  ],
  backgroundMusicPath: null,
};

export const RemotionRoot: React.FC = () => (
  <Composition
    id="DocumentaryVideo"
    component={DocumentaryVideo}
    durationInFrames={300}
    fps={30}
    width={1920}
    height={1080}
    defaultProps={defaultManifest}
    calculateMetadata={({ props }) => ({
      durationInFrames: props.durationInFrames,
      fps: props.fps,
      width: props.width,
      height: props.height,
    })}
  />
);
