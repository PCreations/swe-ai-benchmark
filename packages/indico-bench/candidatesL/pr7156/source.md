# PR #7156: Add file types to paper submissions (#7156)
Merged 2026-01-28; Python app lines changed: 533; app lines: 1074

## PR description
[JACoW] Introduced file types in the peer reviewing part for papers.

**Admin facing**

Click configure button under `Peer Reviewing` > `File types`  
<img width="500" alt="image" src="https://github.com/user-attachments/assets/152d9e95-e454-4567-8684-26414574f11d" />  

Add new file type  
<img width="500" alt="image" src="https://github.com/user-attachments/assets/e141aa9e-7418-4207-b93c-6c1333abc5a6" />  

Fill out form and press 'Submit'. (You can also edit and delete*)  
_*Only works if there are no papers linked to the file type_
<img width="500" alt="image" src="https://github.com/user-attachments/assets/b64b5ba1-dbe9-4765-8a16-9d3e55361044" />


**User facing**
Go to 'My contributions' and click submit button below
<img width="500" alt="image" src="https://github.com/user-attachments/assets/628cb9f1-6c34-431d-b01e-6087584bc8e9" />

Click on plus under your created file types
<img width="500" alt="image" src="https://github.com/user-attachments/assets/7a9e4b30-97b6-4bd9-aba2-3d80d4f2cd80" />

Select file(s) and press OK
<img width="500" alt="image" src="https://github.com/user-attachments/assets/4301e40c-9843-4936-af86-1c20ba8296b1" />

Press submit
<img width="500" alt="image" src="https://github.com/user-attachments/assets/9a56dc5a-e22e-45bf-a9be-7f106d191d7f" />

You get redirected to timeline
<img width="500" alt="image" src="https://github.com/user-attachments/assets/522a9b92-bffc-47a4-a41c-cac696c14c5d" />



## Linked issue #7162: P1:D20260228: Peer-review module:(ND#6): Extra Upload field
#Request #6

---
### Metadata
_Priority_: **1** 
_Deadline_: **20260228**
IAComment: would be nice to have a configurable screen for file types like the editing module. This way, it would be highly customisable by the event admin, plus we could force filenames for LPR as well (this is not the case now and sometimes creates confusion):

<img width="534" height="730" alt="Image" src="https://github.com/user-attachments/assets/6a06fab7-1fe4-484b-837d-b930b36735bf" />

---

### Original request

*Is your feature request related to a problem? Please describe.*

For the IPAC conferences Light Peer Review we use the indico Peer-Review module. The final publisher (IoP) asks us to submit an Ethical compliance statement. It would be good to collect it at the time of submission.

*Describe the solution you'd like*

When author submit their paper to the Peer-Reviewing menu, have the possibility to configure more than one compulsory file to be uploaded.

*Describe alternatives you've considered*
Email manually all authors and track files received, very time consuming!

## Screening notes
Need: Paper reviewing managers want to define file types (e.g. PDF manuscript, source files) with allowed extensions, and authors must upload papers per file type.
Interface a test would need: ['/event/<id>/papers/api/file-types/ (GET/POST)', '/event/<id>/papers/api/file-types/<id> (PATCH/DELETE)', 'PaperFile.file_type', '/event/<id>/papers/api/<contrib_id>/paper/submit']
