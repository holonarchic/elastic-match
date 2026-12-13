/* Fictional developerFolio portfolio.js for tests (matches tests/fixtures/brand_sample.yaml). Not the owner's data. */

import emoji from "react-easy-emoji";

const greeting = {
  username: "Sam Example",
  title: "Hi, I'm Sam.",
  subTitle: emoji("A developer who likes data."),
  resumeLink: "",
  displayGreeting: true
};

const socialMediaLinks = {
  github: "https://github.com/example",
  gmail: "sam@example.com",
  display: true
};

const skillsSection = {
  title: "What I Do",
  skills: [emoji("⚡ Build things")],
  softwareSkills: [
    {skillName: "Python", fontAwesomeClassname: "fab fa-python"},
    {skillName: "Docker", fontAwesomeClassname: "fab fa-docker"},
    {skillName: "Haskell", fontAwesomeClassname: "fas fa-code"}
  ],
  display: true
};

const educationInfo = {
  display: true,
  schools: [
    {
      schoolName: "Example University",
      subHeader: "Master of Science in Computer Science",
      duration: "September 2022 - April 2024"
    },
    {
      schoolName: "Example University",
      subHeader: "Bachelor of Science in Computer Science",
      duration: "September 2018 - April 2022",
      descBullets: ["Dean's Honour Roll (2021)"]
    }
  ]
};

const workExperiences = {
  display: true,
  experience: [
    {
      role: "Software Developer",
      company: "Example Consulting Inc.",
      date: "May 2024 – Present",
      desc: "Data work.",
      descBullets: [
        "Built Python data pipelines for AI job-training apps, cutting processing time by 60%",
        "Led a team of twelve engineers on a quantum compiler"
      ]
    },
    {
      role: "Software Tester",
      company: "Old Widgets Corp",
      date: "May 2021 – December 2021",
      descBullets: ["Executed 100 test cases"]
    }
  ]
};

const bigProjects = {
  title: "Big Projects",
  projects: [
    {
      projectName: "Pipeline Lab",
      projectDesc: "Containerized data pipeline and analysis app with AI parts.",
      footerLink: [{name: "View", url: "https://github.com/example/pipeline-lab"}]
    },
    {
      projectName: "Moon Base",
      projectDesc: "A base on the moon.",
      footerLink: [{name: "View", url: "https://moon.example.com"}]
    }
  ],
  display: true
};

const achievementSection = {
  title: emoji("Achievements"),
  achievementsCards: [
    {
      title: "Google Code-In Finalist",
      subtitle: "Selected as a finalist from 4000 students.",
      footerLink: [{name: "Certification", url: "https://example.com/cert"}]
    }
  ],
  display: false // hidden
};

const blogSection = {
  title: "Blogs",
  blogs: [
    {url: "https://medium.com/@someone/post", title: "Somebody else's post", description: "Not mine."}
  ],
  display: false
};

const talkSection = {
  title: "TALKS",
  talks: [{title: "A talk", subtitle: "Someone else's codelab"}],
  display: true
};

const contactInfo = {
  title: emoji("Contact Me"),
  number: "(555) 555-0100",
  email_address: "sam@example.com"
};

export {greeting, socialMediaLinks, skillsSection, educationInfo, workExperiences, bigProjects, achievementSection,
  blogSection, talkSection, contactInfo};
