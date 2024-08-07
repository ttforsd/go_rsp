# Use the official Go image as the base image
FROM golang:latest

# Set the working directory inside the container
WORKDIR /app

# Copy the Go server source code to the container
COPY . .

# Download the Go modules
RUN go mod download

# Build the Go server executable
RUN go build -o server .


# Set the command to run the server when the container starts
CMD ["./server"]