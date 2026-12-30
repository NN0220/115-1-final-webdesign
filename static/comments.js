document.addEventListener("click", (event) => {
    if (!(event.target instanceof Element)) {
        return;
    }

    const replyButton = event.target.closest(".reply-comment");
    if (replyButton) {
        const parentId = document.getElementById("comment-parent-id");
        const formTitle = document.getElementById("comment-form-title");
        const cancelButton = document.getElementById("cancel-reply");
        const commentInput = document.getElementById("comment-content");

        parentId.value = replyButton.dataset.commentId;
        formTitle.textContent = `回覆 ${replyButton.dataset.commenter}`;
        cancelButton.classList.remove("d-none");
        commentInput.focus();
        return;
    }

    if (event.target.closest("#cancel-reply")) {
        document.getElementById("comment-parent-id").value = "";
        document.getElementById("comment-form-title").textContent = "新增留言";
        document.getElementById("cancel-reply").classList.add("d-none");
    }
});
